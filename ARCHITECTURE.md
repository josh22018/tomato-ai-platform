# Architecture

Exact behaviour is in [SPEC.md](SPEC.md). This page explains the shape of the system and its limits.

## Diagram

```mermaid
flowchart LR
    teams[Product teams] --> caddy[Caddy, HTTPS]
    admin[Admin browser] --> caddy
    caddy -->|/v1| gateway[gateway]
    caddy -->|/admin, /api/eval| control[control_plane]
    caddy -->|/agent| agent[refund agent]
    caddy -->|/mcp| mcp[mcp_server]
    mcp -->|reads traces| pg
    agent -->|OpenAI SDK| gateway
    gateway --> groq[Groq]
    gateway --> gemini[Gemini]
    gateway -->|teams, prompts, cache| pg[(Postgres + pgvector)]
    gateway -->|limits, budgets, streams| redis[(Redis)]
    control --> pg
    redis -->|traces, shadow jobs| worker[worker]
    worker --> pg
    worker -->|eval and shadow calls| gateway
```

The gateway is separate because every product depends on it. The dashboard, worker or agent can stop, and LLM calls
continue.

## One request

1. Check the API key (cached for 10 s).
2. Check requests per minute, fill in the registry prompt, remove personal data, check blocked topics.
3. Reserve the highest possible cost from the budget.
4. Look in the cache.
5. Try models in the order of the team's policy, with retries, circuit breakers and fallback.
6. Send the answer. Then, in the background: correct the reserved cost, store the answer in the cache, queue the trace.

## Data model

```mermaid
erDiagram
    teams ||--o{ api_keys : has
    teams ||--o{ routes : has
    teams ||--o{ cache_entries : owns
    teams ||--o{ traces : makes
    teams ||--o{ shadow_results : makes
    prompts ||--o{ prompt_versions : has
    prompts ||--o{ eval_runs : "is tested by"
    eval_datasets ||--o{ eval_cases : has
    eval_datasets ||--o{ eval_runs : "is used by"
    eval_runs ||--o{ eval_results : has
    eval_cases ||--o{ eval_results : has
    agent_orders ||--o| agent_refunds : "at most one"
```

Redis holds only counters and streams: requests per minute, budgets and work for the worker.

## Trade-offs

| Decision | Why | What it costs |
|---|---|---|
| Reserve the highest cost first, correct it later | Parallel requests cannot overspend together | Near the limit, a request can be refused that would have fitted |
| If Redis is down, let requests through | A Redis problem should not stop every product | No limits or budgets during that time |
| The cache needs the same meaningful words as well as similar embeddings | On 40 test pairs, similarity alone gave 5 wrong answers; with words, 0 | Fewer hits: 5 of 18 rewordings instead of 9 |
| Fall back in a stream only before the first token | Joining text from two models would give a broken answer | A failure in the middle of a stream reaches the client as an error |
| Traces may be dropped, and are counted | Tracing must never slow down or fail a request | The dashboard can miss some requests |
| Circuit breakers live in the gateway's memory | Simple and fast | Each gateway process would learn about an outage separately |
| Teams are cached for 10 s | No database read on most requests | A revoked key works for up to 10 s |
| Personal data is found with patterns | Fast, predictable, easy to explain | It misses names and addresses |
| One VM with Docker Compose | One person can run it and explain it | The VM is a single point of failure |

## What breaks first at 10x traffic

Measured today: one gateway process on a laptop, 50 concurrent streams. This list is my expectation, not a test.

1. **Provider rate limits.** They are reached long before our own code is the problem. Fix: higher paid limits, more
   providers.
2. **The single gateway process.** Python uses one CPU core here, and the load test with only cache hits already fills
   it. Fix: several gateway processes behind Caddy. Limits and budgets are already shared through Redis; the circuit
   breakers would be separate for each process, or move to Redis.
3. **Embeddings.** They are CPU work inside the gateway. Fix: a separate embedding service.
4. **The `traces` table.** The dashboard computes percentiles from raw rows, and we keep 35 days of them. Fix: hourly
   summaries and monthly partitions.
5. **Shadow traffic and evals.** The worker makes shadow calls one at a time, so a high percentage would build a queue.
   Fix: more workers, each with its own consumer name.
