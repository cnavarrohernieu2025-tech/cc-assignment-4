import asyncio
import logging
import os
import random
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

from azure.ai.textanalytics import TextAnalyticsClient
from azure.core.exceptions import HttpResponseError, ServiceRequestError
from azure.cosmos import CosmosClient
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient, StandardBlobTier
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("pipeline")

STORAGE_ACCOUNT = os.environ["STORAGE_ACCOUNT"]
COSMOS_ENDPOINT = os.environ["COSMOS_ENDPOINT"]
AI_ENDPOINT = os.environ["AI_ENDPOINT"]
AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "8.0"))
MAX_AI_RETRIES = int(os.getenv("MAX_AI_RETRIES", "3"))

# Single DefaultAzureCredential instance — authenticates via System-Assigned Managed Identity (zero keys)
credential = DefaultAzureCredential()

blob_service = BlobServiceClient(
    account_url=f"https://{STORAGE_ACCOUNT}.blob.core.windows.net",
    credential=credential,
)
cosmos_client = CosmosClient(url=COSMOS_ENDPOINT, credential=credential)
cosmos_container = cosmos_client.get_database_client("pipeline_db").get_container_client("documents")
ai_client = TextAnalyticsClient(endpoint=AI_ENDPOINT, credential=credential)

app = FastAPI(title="Assignment 4 — Resilient Azure Data & AI Pipeline", version="1.0.0")


class DocumentIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(..., min_length=1, max_length=64, description="Cosmos DB partition key")
    author: str = Field(default="anonymous")
    content: str = Field(..., min_length=10)


def _call_azure_ai_sync(text: str, simulate_rate_limit: bool = False, simulate_failure: bool = False) -> dict:
    """Calls Azure AI Foundry Language (Summarization + Key Phrase Extraction) with 429 retry/backoff."""
    attempts = 0
    while True:
        attempts += 1
        try:
            if simulate_failure:
                raise ServiceRequestError("Simulated upstream Azure AI Foundry outage (503 Service Unavailable)")
            if simulate_rate_limit and attempts == 1:
                err = HttpResponseError(message="Simulated 429 Too Many Requests from Azure AI Foundry")
                err.status_code = 429
                err.headers = {"Retry-After": "1"}
                raise err

            # 1. Key Phrase Extraction
            kp_result = ai_client.extract_key_phrases([text])[0]
            if kp_result.is_error:
                raise RuntimeError(f"KeyPhraseError: {kp_result.error.message}")

            # 2. Extractive Summarization (long-running polling API)
            poller = ai_client.begin_extract_summary([text], max_sentence_count=2)
            summary_docs = list(poller.result())
            first_doc = summary_docs[0]
            if first_doc.is_error:
                raise RuntimeError(f"SummaryError: {first_doc.error.message}")

            summary_text = " ".join(s.text for s in first_doc.sentences).strip()
            return {
                "ai_status": "succeeded",
                "attempts": attempts,
                "summary": summary_text or text[:180],
                "key_phrases": list(kp_result.key_phrases[:8]),
            }

        except HttpResponseError as exc:
            if exc.status_code == 429 and attempts <= MAX_AI_RETRIES:
                retry_after = float((exc.headers or {}).get("Retry-After", 2 ** (attempts - 1)))
                sleep_s = min(retry_after + random.uniform(0.1, 0.4), 5.0)
                logger.warning("AI 429 Rate Limit hit (attempt %d/%d). Sleeping %.2fs...", attempts, MAX_AI_RETRIES, sleep_s)
                time.sleep(sleep_s)
                continue
            raise
        except Exception as exc:
            if attempts <= 2:
                time.sleep(0.5 * attempts)
                continue
            raise exc


@app.get("/health")
def health():
    return {
        "status": "ok",
        "auth_mode": "ManagedIdentity (DefaultAzureCredential)",
        "storage_tier": "Hot",
        "cosmos_partition_key": "/category",
    }


@app.post("/ingest")
async def ingest_document(
    doc: DocumentIn,
    simulate_rate_limit: bool = Query(default=False, description="Simulate an HTTP 429 throttle from AI Foundry"),
    simulate_ai_failure: bool = Query(default=False, description="Simulate an AI outage to test graceful degradation"),
):
    doc_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()
    blob_name = f"{doc.category.lower()}/{doc_id}.txt"

    # Step 1: Durable ingestion into Azure Blob Storage (Hot tier) via Managed Identity
    t0 = time.perf_counter()
    blob_client = blob_service.get_blob_client(container="documents", blob=blob_name)
    await asyncio.to_thread(
        blob_client.upload_blob,
        doc.content.encode("utf-8"),
        overwrite=True,
        standard_blob_tier=StandardBlobTier.Hot,
    )
    blob_latency_ms = round((time.perf_counter() - t0) * 1000, 2)

    # Step 2: AI Foundry enrichment with timeout, 429 exponential backoff, and graceful fallback
    t1 = time.perf_counter()
    try:
        ai_output = await asyncio.wait_for(
            asyncio.to_thread(_call_azure_ai_sync, doc.content, simulate_rate_limit, simulate_ai_failure),
            timeout=AI_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.error("AI enrichment degraded for doc %s: %s", doc_id, exc)
        first_sentence = doc.content.split(".")[0].strip()
        ai_output = {
            "ai_status": "degraded_fallback",
            "attempts": MAX_AI_RETRIES,
            "error": str(exc),
            "summary": f"[Fallback excerpt] {first_sentence[:180]}",
            "key_phrases": [],
        }
    ai_latency_ms = round((time.perf_counter() - t1) * 1000, 2)

    # Step 3: Persist structured record to Cosmos DB partitioned by /category
    record = {
        "id": doc_id,
        "category": doc.category.lower(),
        "title": doc.title,
        "author": doc.author,
        "word_count": len(doc.content.split()),
        "blob_path": f"documents/{blob_name}",
        "storage_tier": "Hot",
        "ai_status": ai_output["ai_status"],
        "ai_attempts": ai_output["attempts"],
        "summary": ai_output["summary"],
        "key_phrases": ai_output["key_phrases"],
        "latencies_ms": {
            "blob_storage": blob_latency_ms,
            "ai_foundry": ai_latency_ms,
        },
        "created_at": created_at,
    }

    t2 = time.perf_counter()
    await asyncio.to_thread(cosmos_container.create_item, body=record)
    db_latency_ms = round((time.perf_counter() - t2) * 1000, 2)
    record["latencies_ms"]["cosmos_db"] = db_latency_ms

    return record


@app.get("/records")
async def query_records(
    category: str = Query(..., description="Partition key (/category) for single-partition Cosmos DB query"),
    limit: int = Query(default=10, ge=1, le=50),
):
    t0 = time.perf_counter()
    query = "SELECT TOP @limit c.id, c.category, c.title, c.author, c.word_count, c.ai_status, c.summary, c.key_phrases, c.blob_path, c.created_at FROM c WHERE c.category = @category ORDER BY c.created_at DESC"
    params = [
        {"name": "@category", "value": category.lower()},
        {"name": "@limit", "value": limit},
    ]
    items = await asyncio.to_thread(
        lambda: list(
            cosmos_container.query_items(
                query=query,
                parameters=params,
                partition_key=category.lower(),
            )
        )
    )
    query_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "partition_key": category.lower(),
        "count": len(items),
        "cosmos_query_latency_ms": query_latency_ms,
        "records": items,
    }
