#!/usr/bin/env bash
set -e
API="https://api-cc-assign4-1055724515.kindbeach-1f895b11.francecentral.azurecontainerapps.io"

echo "Waiting for container startup..."
for i in $(seq 1 24); do
  if curl -fsS "$API/health" >/dev/null 2>&1; then
    echo "API is live!"
    break
  fi
  sleep 5
done

{
  echo "=== 1. HEALTH CHECK (Managed Identity + Tier + Partition Key) ==="
  curl -sS "$API/health" | python3 -m json.tool

  echo ""
  echo "=== 2. END-TO-END INGESTION + AZURE AI FOUNDRY SUMMARIZATION & EXTRACTION ==="
  curl -sS -X POST "$API/ingest" \
    -H "Content-Type: application/json" \
    -d '{"title":"Distributed Consensus in Cloud Storage","category":"architecture","author":"Carlota Navarro","content":"Modern cloud storage systems rely on consensus protocols like Raft and Paxos to replicate state across availability zones. By separating compute from durable blob storage and partitioning metadata by tenant or category, distributed pipelines sustain high write throughput while isolating noisy neighbors. However, downstream AI enrichment services introduce high latency and strict token rate limits, requiring asynchronous queues, bounded retries with exponential backoff, and graceful degradation when upstream models throttle or fail."}' | python3 -m json.tool

  echo ""
  echo "=== 3. RATE LIMIT RESILIENCE (HTTP 429 + Retry-After Backoff) ==="
  curl -sS -X POST "$API/ingest?simulate_rate_limit=true" \
    -H "Content-Type: application/json" \
    -d '{"title":"Handling HTTP 429 Throttling in AI Pipelines","category":"architecture","author":"Carlota Navarro","content":"Managed AI endpoints enforce strict requests-per-minute and tokens-per-minute quotas. When a service returns HTTP 429, clients must honor the Retry-After header and apply jittered exponential backoff rather than retrying immediately in a tight loop."}' | python3 -m json.tool

  echo ""
  echo "=== 4. FAILURE RESILIENCE (Graceful Fallback When AI Fails) ==="
  curl -sS -X POST "$API/ingest?simulate_ai_failure=true" \
    -H "Content-Type: application/json" \
    -d '{"title":"Durable Storage First Pattern","category":"architecture","author":"Carlota Navarro","content":"Persisting raw payloads to Azure Blob Storage before invoking external AI enrichment guarantees zero data loss even during regional AI outages."}' | python3 -m json.tool

  echo ""
  echo "=== 5. QUERY ENDPOINT (Single-Partition Cosmos DB Query on /category) ==="
  curl -sS "$API/records?category=architecture&limit=5" | python3 -m json.tool
} | tee evidence/e2e_output.txt
