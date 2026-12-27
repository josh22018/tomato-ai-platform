# Tomato AI Platform

An OpenAI-compatible LLM gateway: one API over Groq and Gemini, with routing, retries, fallback, circuit
breakers, budgets, guardrails and a semantic cache. Design: [SPEC.md](SPEC.md). Plan: [PLAN.md](PLAN.md).
Trade-offs and limits: [ARCHITECTURE.md](ARCHITECTURE.md). Deployment and backups: [docs/DEPLOY.md](docs/DEPLOY.md). Code walkthrough: [docs/NOTES.md](docs/NOTES.md).

## Live

**https://54-66-146-241.sslip.io** (AWS, one VM)

| What | Where | Login |
|---|---|---|
| Guide: what to try, step by step | [/guide](https://54-66-146-241.sslip.io/guide) | None |
| Refund agent | [/agent](https://54-66-146-241.sslip.io/agent) | None |
| Dashboard and admin pages | [/admin](https://54-66-146-241.sslip.io/admin) | None to look. Changing something needs the admin password |
| API | `POST /v1/chat/completions` | `curl -X POST https://54-66-146-241.sslip.io/api/eval/team` returns a key |

## Setup

Needs Docker, and [uv](https://docs.astral.sh/uv/) for the tests.

```bash
scripts/create_env.sh    # then set GROQ_API_KEY, GEMINI_API_KEY and EVAL_HOOKS_ENABLED=true in .env
docker compose up -d --build --wait gateway control_plane worker agent mcp_server caddy
```

## Try it

```bash
curl -X POST localhost/api/eval/team          # returns {"api_key": "..."}
export KEY=tmt_...

curl -i localhost/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Say hello"}]}'

# Streaming, with Groq failing for this request only
curl -iN localhost/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -H "X-Tomato-Chaos: fail-provider=groq" \
  -d '{"model": "auto", "stream": true, "messages": [{"role": "user", "content": "Say hello"}]}'
```

## Pages

| Page | What it shows |
|---|---|
| `/admin` | Dashboard: latency, errors, spend by team, cache hit rate, every trace with its fallback chain |
| `/admin/teams` | Create teams; edit limits, budgets, blocked topics, cache and routing policies; create and revoke keys |
| `/admin/prompts` | Prompt versions, and promoting one without a deploy |
| `/admin/evals` | Two prompt versions on two models: accuracy, latency, cost |
| `/admin/shadow` | Live model against a candidate, on copies of real requests |
| `/agent` | The refund agent. No login needed |
| `/mcp` | MCP server: ask an AI assistant "which team spent the most yesterday?" ([setup](docs/DEPLOY.md)) |

Anyone can look at the admin pages. Changes need `ADMIN_PASSWORD` from `.env`. ORD-1001 and ORD-1002 can be refunded; the other orders each break
one rule.

## Tests

```bash
uv run pytest            # unit tests; contract tests are skipped

# Contract tests on the full stack with a fake upstream: no keys, no cost
docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build --wait \
  gateway control_plane worker agent mcp_server fake_upstream caddy
CONTRACT_BASE_URL=http://localhost TEST_REDIS_URL=redis://localhost:56379/1 uv run pytest

uv run python -m scripts.check_live https://your-domain   # checks a deployed platform; about 20 LLM calls
uv run python -m scripts.measure_cache   # why the cache checks words as well as similarity
```

## Load test

50 concurrent streams, 1000 requests per test, against the mock provider (first token after 200 ms). One gateway
process, everything on one Apple M2 laptop in Docker, 23 Dec 2026. Two runs; no request failed. Target: overhead p95
below 50 ms.

| Test | Gateway overhead p50 | Gateway overhead p95 | Added delay seen by the client, p95 | Target met |
|---|---|---|---|---|
| Cache off | 0.9 ms | 3.0 ms | 55 to 60 ms | Yes |
| Cache on, all misses | 5 to 6 ms | 11 to 20 ms | 77 to 79 ms | Yes |
| Cache on, all hits | 9 to 65 ms | 67 to 77 ms | 328 to 636 ms | **No** |

- **Gateway overhead** is `X-Tomato-Overhead-Ms`: total time minus time waiting for the provider.
- **The client sees more delay than the gateway reports**, because the header cannot include time in Docker's network,
  Caddy, or the queue before the gateway reads the request. The load generator's own work is in there too.
- **All hits** has no 200 ms wait, so 50 clients send as fast as they can and keep the single process fully busy. The
  delay is mostly queueing. A hit is still much faster than a real model call. More gateway processes would help.

```bash
docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build --wait gateway control_plane worker caddy
uv run python -m loadtest.run http://localhost
```

## Feature status

| Item | Status |
|---|---|
| M1 Gateway | Built; works with real Groq and real Gemini |
| M2 Routing and resilience | Built; works on the live site: Groq to Gemini, Gemini to Groq, and a switch in the middle of a tool conversation. `gemini-3.8-flash` was overloaded at Google on 27 Dec, and `gemini-2.5-flash-lite` is closed to new accounts; the gateway skips both |
| M3 Budgets and limits | Built; concurrency tested on real Redis |
| M4 Semantic cache | Built; tested on real pgvector. Hit rate is on the dashboard |
| M5 Guardrails | Built; JSON repair tested against a fake upstream |
| M6 Prompt registry and evals | Built; run on the live site with two real models, see below |
| M7 Observability | Built; tested with the worker killed |
| M8 Reference agent | Built; works on the live site, on Groq with Gemini as backup |
| G1 Admin UI | Built; tested from creating a team to revoking its key |
| G2 Load test | Done. Under 50 ms p95 except for a burst of only cache hits, see below |
| G3 Shadow traffic | Built; tested against a fake upstream |
| Bonus: MCP server | Built; read-only, tested with the official MCP client |

Deployed on 27 December 2026.

## Eval results

`support-triage` prompt, 30 cases, on the live site with real models, 27 Dec 2026. 120 answers, no failed calls.

| Prompt | Model | Accuracy | Latency p50 | Cost of 30 answers |
|---|---|---|---|---|
| v2 | openai/gpt-oss-20b | 96.7% | 239 ms | ₹0.092 |
| v2 | gemini-3.5-flash-lite | 96.7% | 1192 ms | ₹0.874 |
| v1 | openai/gpt-oss-20b | 0% | 269 ms | ₹0.098 |
| v1 | gemini-3.5-flash-lite | 0% | 874 ms | ₹0.261 |

v1 describes the message in a sentence. v2 must reply with one label, which is what the check compares, so v1 scores 0
by design of the check. With v2 both models are equally accurate, and `gpt-oss-20b` is about 9 times cheaper. Both
failed the same case: a question about the refund policy, which they labelled `refund` instead of `other`.

## AI usage log

| Date | Tool | Used for |
|---|---|---|
| 23 Dec 2026 | Claude Code (Opus 5.6) | Drafted the spec and plan from my brief; wrote the Phase 1 code, tests and docs for my review |
| 23 Dec 2026 | Claude Code (Opus 5.6) | Wrote Phase 2: limits, guardrails, cache, their tests, and the cache measurements |
| 23 Dec 2026 | Claude Code (Opus 5.6) | Wrote Phase 3: traces, worker, dashboard, prompt registry, evals, refund agent and their tests |
| 23 Dec 2026 | Claude Code (Opus 5.6) | Wrote Phase 4: admin pages, load test and the fixes it led to, shadow traffic, ARCHITECTURE.md |
| 24 Dec 2026 | Claude Code (Opus 5.6) | Wrote 30 eval cases, crash tests and the trace fix they led to, cleanup, backup, deploy guide and live check |
| 25 Dec 2026 | Claude Code (Opus 5.6) | Reviewed the code against the provider docs before going live, and fixed what it found (see docs/NOTES.md) |
| 26 Dec 2026 | Claude Code (Opus 5.6) | Wrote the MCP server and its tests |
| 27 Dec 2026 | Claude Code (Opus 5.6) | Tested with real Groq and Gemini and fixed what that showed; deployed; designed the web pages and drew their pictures |
