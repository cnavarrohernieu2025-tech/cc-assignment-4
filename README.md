# Assignment 4 — Resilient Data & AI Pipeline on Azure

An end-to-end, keyless cloud data ingestion and AI enrichment pipeline built on **Azure Container Apps (FastAPI)**, **Azure Blob Storage (`Hot` tier)**, **Azure AI Foundry Language (Summarization + Key Phrase Extraction)**, and **Azure Cosmos DB (Serverless, partitioned by `/category`)**.

---

## Part A — System Architecture & Data Layer Design

```mermaid
flowchart LR
    Client["Client / Producer"] -->|POST /ingest & GET /records| API["Azure Container App\n(FastAPI + Uvicorn)"]
    API -->|User-Assigned Managed Identity\nDefaultAzureCredential| Entra["Microsoft Entra ID\n(Zero Keys / Secrets)"]
    API -->|1. Raw Payload\nHot Tier| Blob["Azure Blob Storage\nContainer: documents/"]
    API -->|2. Summarize + Key Phrases\nTimeout + 429 Backoff| AI["Azure AI Foundry\n(Language Service)"]
    API -->|3. Enriched Record\nPK: /category| Cosmos["Azure Cosmos DB\n(Serverless NoSQL)"]