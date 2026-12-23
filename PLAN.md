# PLAN

Deadline: Sun 27 Dec 2026, 11:59 PM IST. Design is in [SPEC.md](SPEC.md).

Each phase ends with passing tests, a curl walkthrough, a `docs/NOTES.md` entry, a commit, a redeploy, and a stop for review.

| Phase | Target | Scope | Points |
|---|---|---|---|
| 1 | Thu 24 Dec | Skeleton, M1, M2, contract, **live deployment** | 30 |
| 2 | Fri 25 Dec | M3, M5, M4 | 30 |
| 3 | Sat 26 Dec | M7, M6, M8 | 30 |
| 4 | Sun 27 Dec, freeze at 6 PM | G1, G2, docs, then G3 and MCP | 10 + good-to-haves |

Mandatory items score only on the live link, so we deploy in Phase 1 and redeploy after every phase.

## Phase 1: gateway, routing, resilience

1. Check the three open provider questions in SPEC section 10 with real keys.
2. `pyproject.toml`, Dockerfile, `docker-compose.yml`, Caddyfile, `.env.example`.
3. `shared/`: config, pricing, tables, first migration, PII redactor.
4. `gateway/`: auth, provider adapters, streaming, tool calls, OpenAI-shaped errors.
5. `gateway/`: routing strategies, circuit breaker, retry and fallback, chaos header.
6. `control_plane/`: the two eval hooks.
7. Deploy to the VM and run the contract tests against the live URL.

The redactor moves here from Phase 2 because Phase 1 is public: it should not leak PII, even for a day.

**Done when**
- [ ] The OpenAI SDK works against the live URL: plain, streaming, and tools, on both providers.
- [ ] Failing either provider with the chaos header still returns 200, streaming and non-streaming.
- [ ] A chaos request leaves the breaker CLOSED.
- [ ] Tests pass for strategies, fallback, breaker transitions, redaction and the contract.

## Phase 2: limits, guardrails, cache

1. RPM and budget Lua scripts; reserve and settle.
2. Blocked topics, JSON schema validation with one repair.
3. Semantic cache, literal guard, SSE replay.
4. Measure the cache threshold on about 30 labelled question pairs.

**Done when**
- [ ] 50 concurrent requests cannot exceed an RPM or budget limit that allows only some of them.
- [ ] Every 429 has a correct `Retry-After`.
- [ ] Two teams asking the same question never share an entry; order 1234 never answers order 1235.
- [ ] Broken JSON is repaired once, then returns a clear error.

## Phase 3: tracing, evals, agent

1. Trace queue, worker, dashboard (p50/p95, error rate, spend by team, cache hit rate).
2. Prompt registry: versions, promote, gateway lookup.
3. Eval datasets, runner, comparison page.
4. Refund agent with a small web page.

**Done when**
- [ ] The gateway keeps answering with the worker stopped, and traces arrive once it restarts.
- [ ] Promoting a prompt changes live behaviour within 10 s.
- [ ] One eval run compares v1 and v2 on two models: accuracy, latency, ₹.
- [ ] A refund conversation appears in the dashboard, and an ineligible order cannot be refunded.

## Phase 4: admin, load test, polish

1. G1: admin UI for teams, keys, budgets and policies.
2. G2: 50 concurrent streams against the mock provider; numbers in the README.
3. README, ARCHITECTURE.md, AI usage log.
4. Fresh-clone test: follow the README from nothing.
5. Only if time remains: G3 shadow report, then the MCP server.

**If we fall behind,** cut in this order: MCP server, G3, admin UI styling. Never cut the live deployment or contract tests.

## Risks

| Risk | Plan |
|---|---|
| **Groq quotas.** Its docs show 10 requests/min and 100/day per model, without clearly saying which plan. Automated tests could use that up | Check the account's real limits before Phase 1 and move to a paid plan if they are that low. Cooldowns and fallback soften it |
| **Load test and the cache.** Embedding is CPU work, so 50 simultaneous lookups will queue and may exceed 50 ms | Run embedding in a thread. Publish cache-on and cache-off numbers separately |
| **Gemini price doubles on 1 Jan 2027**, possibly during judging | Update `shared/pricing.py` on that date |
| **Public eval hook** lets anyone create a team that spends money | ₹20 default budget, plus a hard spending cap in both provider consoles |
| **Phase 3 is the largest** | Start it on Friday night if Phase 2 finishes early |

## Needed from Josh before Phase 1

- [ ] Docker Desktop running.
- [ ] `GROQ_API_KEY` and `GEMINI_API_KEY` in a local `.env`. Never paste them into chat.
- [ ] The Groq limits shown on your account page.
- [ ] A VM (2 vCPU, 4 GB RAM, Ubuntu) with ports 80 and 443 open, and a domain or subdomain pointing to it.
- [ ] An empty GitHub repo for this project.
