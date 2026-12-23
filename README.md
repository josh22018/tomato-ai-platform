# Tomato AI Platform

An OpenAI-compatible LLM gateway: one API over Groq and Gemini, with routing, retries, fallback, circuit
breakers, budgets, guardrails and a semantic cache. Design: [SPEC.md](SPEC.md). Plan: [PLAN.md](PLAN.md). Code walkthrough: [docs/NOTES.md](docs/NOTES.md).

## Setup

Needs Docker, and [uv](https://docs.astral.sh/uv/) for the tests.

```bash
scripts/create_env.sh    # then set GROQ_API_KEY, GEMINI_API_KEY and EVAL_HOOKS_ENABLED=true in .env
docker compose up -d --build --wait gateway control_plane worker agent caddy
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
| `/admin/prompts` | Prompt versions, and promoting one without a deploy |
| `/admin/evals` | Two prompt versions on two models: accuracy, latency, cost |
| `/agent` | The refund agent. No login needed |

The admin password is `ADMIN_PASSWORD` in `.env`. ORD-1001 and ORD-1002 can be refunded; the other orders each break
one rule.

## Tests

```bash
uv run pytest            # unit tests; contract tests are skipped

# Contract tests on the full stack with a fake upstream: no keys, no cost
docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build --wait \
  gateway control_plane worker agent fake_upstream caddy
CONTRACT_BASE_URL=http://localhost TEST_REDIS_URL=redis://localhost:56379/1 uv run pytest

uv run python -m scripts.measure_cache   # why the cache checks words as well as similarity
```

## Feature status

| Item | Status |
|---|---|
| M1 Gateway | Built; tested against a fake upstream, not yet against the real providers |
| M2 Routing and resilience | Built; tested against a fake upstream, not yet against the real providers |
| M3 Budgets and limits | Built; concurrency tested on real Redis |
| M4 Semantic cache | Built; tested on real pgvector. Hit rate is on the dashboard |
| M5 Guardrails | Built; JSON repair tested against a fake upstream |
| M6 Prompt registry and evals | Built; accuracy numbers need the real providers |
| M7 Observability | Built; tested with the worker killed |
| M8 Reference agent | Built; tested against a fake upstream |
| G1, G2, G3 | Not started |

Not deployed yet.

## AI usage log

| Date | Tool | Used for |
|---|---|---|
| 23 Dec 2026 | Claude Code (Opus 5.6) | Drafted the spec and plan from my brief; wrote the Phase 1 code, tests and docs for my review |
| 23 Dec 2026 | Claude Code (Opus 5.6) | Wrote Phase 2: limits, guardrails, cache, their tests, and the cache measurements |
| 23 Dec 2026 | Claude Code (Opus 5.6) | Wrote Phase 3: traces, worker, dashboard, prompt registry, evals, refund agent and their tests |
