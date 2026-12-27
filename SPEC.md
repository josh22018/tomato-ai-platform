# Tomato AI Platform: SPEC

An OpenAI-compatible LLM gateway for Tomato's 40 product teams, plus a refund agent that proves it works.
Build order is in [PLAN.md](PLAN.md). Choices the brief left open are in [Assumptions](#12-assumptions).

## 1. Services

```mermaid
flowchart LR
    client[Product teams] --> caddy[Caddy, HTTPS]
    judge[Admin / judge browser] --> caddy
    caddy -->|/v1/*| gateway[gateway: data plane]
    caddy -->|/admin, /api/eval/*| control[control_plane]
    caddy -->|/agent| agent[refund agent]
    caddy -->|/mcp| mcp[mcp_server]
    mcp --> pg
    agent -->|OpenAI SDK| gateway
    gateway --> groq[Groq]
    gateway --> gemini[Gemini]
    gateway -->|config reads, cache| pg[(Postgres + pgvector)]
    gateway -->|limits, budgets, XADD| redis[(Redis)]
    control --> pg
    redis -->|traces, shadow jobs| worker[worker]
    worker --> pg
    worker -->|eval calls| gateway
```

| Service | Does | If it is down |
|---|---|---|
| `gateway` | Every LLM call | Product teams are down, so it stays small |
| `control_plane` | Admin UI, dashboard, prompt registry, eval hooks | LLM calls continue; config is frozen |
| `worker` | Stores traces, runs evals and shadow calls | LLM calls continue; traces queue in Redis |
| `agent` | Refund demo | Nothing else is affected |
| `mcp_server` | Answers an AI assistant's questions about spending and health, from the traces | Nothing else is affected |

All Python services share one `pyproject.toml` and one Docker image, started with different commands.
Alembic migrations run in a one-shot `migrate` container before the others start.

## 2. Public contract

These names are fixed. Contract tests cover each one.

| Item | Behaviour |
|---|---|
| `POST /v1/chat/completions` | OpenAI request and response. Supports `stream`, `tools`, `response_format`. SSE ends with `data: [DONE]` |
| `Authorization: Bearer <key>` | Missing, unknown or revoked key → 401 |
| `X-Tomato-Chaos: fail-provider=<name>` | That provider fails for this request only |
| `POST /api/eval/team` | Optional `{"rpm", "budget_inr", "blocked_topics"}` → `{"api_key": "..."}` |
| `GET /api/eval/providers` | `{"providers": ["groq", "gemini"]}` |

The two eval hooks return 404 unless `EVAL_HOOKS_ENABLED=true`.

Additions of our own, all optional:

| Item | Purpose |
|---|---|
| Body field `prompt: {"id", "version"?, "variables"}` | Use a registry prompt as the system message |
| Request header `X-Tomato-No-Fallback: true` | Eval runs must measure exactly the model they name |
| Request header `X-Tomato-Cache: bypass` | Eval runs must not measure the cache |
| Response headers `X-Tomato-Request-Id`, `-Provider`, `-Model`, `-Cache` (`hit`, `miss`, `skip`), `-Overhead-Ms`, `-Cost-Inr` | Debugging and the load test |

Errors always have this shape: `{"error": {"message", "type", "code"}}`.

| Status | `code` | When |
|---|---|---|
| 400 | `invalid_request` | Malformed body, or `n` other than 1 |
| 400 | `blocked_topic` | A team guardrail matched |
| 400 | `invalid_prompt` | Unknown registry prompt or missing variable |
| 422 | `model_rejected` | The one allowed model refused, with `X-Tomato-No-Fallback: true` |
| 401 | `invalid_api_key` | Bad key |
| 413 | `request_too_large` | Body over 1 MB |
| 429 | `rate_limit_exceeded` | RPM reached; has `Retry-After` |
| 429 | `budget_exceeded` | ₹ or token budget reached; has `Retry-After` |
| 502 | `schema_validation_failed` | Output still invalid after one repair |
| 502 | `gateway_unavailable` | Caddy could not reach the gateway for 15 s |
| 503 | `all_providers_failed` | Every candidate failed or is unavailable |

## 3. Request lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant P as Postgres
    participant L as Provider
    participant W as Worker
    C->>G: POST /v1/chat/completions
    G->>G: 1. authenticate (10 s in-process cache)
    G->>R: 2. RPM check
    G->>G: 3. render prompt, redact PII, check blocked topics
    G->>R: 4. reserve estimated budget
    G->>P: 5. semantic cache lookup
    G->>L: 6. route, retry, fall back
    L-->>G: tokens
    G-->>C: tokens
    Note over C,G: hot path ends at the last byte
    G->>R: 7. settle budget with reported usage
    G->>P: 8. store cache entry
    G->>R: 9. XADD trace
    W->>P: insert trace
```

**The hot path ends when the last byte reaches the client.** Steps 7–9 run in a background task.

Why this order:

- **RPM comes first** so rejected traffic is cheap.
- **Redaction comes before the cache, provider and traces**, so none of them can see raw PII.
- **Budget comes before the cache**, so an exhausted team gets a 429 even for a repeated question.
  A cache hit then releases its reservation and costs ₹0.

If the client disconnects, we close the upstream stream and still run steps 7 and 9. The provider's final
usage never arrives in that case, so tokens are estimated and the trace has `usage_estimated = true`.

## 4. Data model

Postgres. Every table also has `created_at`.

| Table | Columns |
|---|---|
| `teams` | id, name, rpm_limit, budget_inr, budget_tokens, blocked_topics (text[]), cache_enabled, cache_threshold, cache_ttl_seconds, cache_max_temperature, is_eval |
| `api_keys` | id, team_id, key_hash (unique), key_prefix, revoked_at |
| `routes` | id, team_id, name, strategy, models (text[]), shadow_model, shadow_percent; unique (team_id, name) |
| `prompts` | id, name (unique), active_version |
| `prompt_versions` | id, prompt_id, version, template; unique (prompt_id, version); never edited |
| `eval_datasets` | id, name |
| `eval_cases` | id, dataset_id, variables (jsonb), user_message, expected, check_type (`exact`, `contains`) |
| `eval_runs` | id, dataset_id, prompt_id, versions (int[]), models (text[]), status |
| `eval_results` | id, run_id, case_id, version, model, passed, output, error, latency_ms, cost_inr; unique (run_id, case_id, version, model) |
| `cache_entries` | id, team_id, scope_hash, question (redacted), meaningful_words, embedding vector(384), answer, model, expires_at |
| `traces` | request_id (primary key), team_id, created_at, route, provider, model, prompt, status_code, status, cache_status, input_tokens, output_tokens, usage_estimated, cost_inr, latency_ms, first_token_ms, overhead_ms, attempts (jsonb: the fallback chain), preview (redacted) |
| `shadow_results` | request_id (primary key), created_at, team_id, route, question, live_model, shadow_model, both answers (redacted), latencies, costs, shadow_error |
| `agent_orders`, `agent_refunds` | Mock data. `agent_refunds.order_id` is unique, so a refund cannot be issued twice |

**API keys** look like `tmt_<32 random bytes>` and are shown once. We store SHA-256. A slow hash such as bcrypt
protects guessable passwords; a 256-bit random key cannot be guessed, and bcrypt would slow every request.

**Models and prices** live in `shared/pricing.py`, so a price change is a reviewed commit.
Prices were read from the provider docs on 25 Dec 2026, in USD per 1M tokens (input / output):

| Provider | Model | Price | Quality rank |
|---|---|---|---|
| gemini | `gemini-3.8-flash` | 0.75 / 3.75, **doubles on 1 Jan 2027** | 1 |
| groq | `openai/gpt-oss-120b` | 0.33 / 0.71 | 2 |
| gemini | `gemini-3.5-flash-lite` | 0.30 / 2.50 | 3 |
| gemini | `gemini-2.5-flash-lite` | 0.10 / 0.40 | 4 |
| groq | `openai/gpt-oss-20b` | 0.17 / 0.36 | 5 |

Google gives access to `gemini-2.5-flash-lite` only to accounts that used Gemini 2.5 before. If ours is refused, the
gateway moves on to the next model. The price change on 1 January is already in the code and applies by itself.

The quality rank is my starting judgement and should be revised with our own eval results.
₹ price = USD price × `USD_TO_INR` (env).

**Redis keys**

| Key | Type | Purpose |
|---|---|---|
| `rpm:{key_id}` | sorted set | Request times in the last 60 s |
| `budget:{team_id}:{yyyymm}`, `budget:all-eval-teams:{yyyymm}` | hash: `inr`, `tokens` | Spend plus in-flight reservations |
| `traces` | stream | Traces on their way to the worker |

## 5. Routing

A **route** is a named policy owned by a team: a strategy and a list of models. Every team gets a route called
`default`. New routes must include models from at least two providers, so fallback is always possible.

**Choosing the route from the `model` field:**

1. It is one of the team's route names → use that route.
2. It is a model in our catalogue → try that model first, then the `default` route's order.
3. Anything else, including `auto` → use `default`.

**Ordering the route's models:**

| Strategy | Sort by |
|---|---|
| `cheapest` | Estimated input tokens × input price + expected output tokens × output price |
| `fastest` | EWMA latency: `new = 0.2 × sample + 0.8 × old`. Streaming (time to first token) and non-streaming (total time) are tracked separately. A model with no sample in the last 5 minutes sorts first, so it is measured again |
| `best_quality` | Static quality rank |

**Trying the models:**

```text
for model in ordered_models:
    skip if its provider already failed in this request
    skip if the model is cooling down after a 429
    skip if the provider's breaker does not allow a request

    for attempt in 1..2:
        call the provider
        success            -> record success, return
        429                -> cool this model down for Retry-After; next model
        5xx, no connection -> record breaker failure; back off and retry once,
                              then mark the provider failed; next model
        timeout            -> record breaker failure; mark the provider failed; next model
        401, 402           -> our API key is wrong or has no credit; mark the provider failed; next model
        403, 404, 413      -> we may not use this model, it is retired, or the prompt is too long; next model
        other 4xx          -> remember the refusal; mark the provider failed; next model
if a provider refused the request: return that 400
return 503 all_providers_failed
```

- **A 400 goes to one more provider** before the client sees it, because providers accept different things, such as each
  other's tool calls. A request that really is wrong costs one extra call, which providers do not charge for.
- **Without fallback** (`X-Tomato-No-Fallback: true`), a refused model gives 422 `model_rejected`, not 503.
- **Backoff** is exponential with full jitter: `sleep(random(0, min(2 s, 0.2 s × 2^attempt)))`.
- **429s** are retried on the same model only if `Retry-After` is at most 1 s. Otherwise waiting costs more than moving on.
- **If every remaining model is cooling down** and one is ready within 5 s, wait for it and make one more pass.
- **Timeouts are not retried on the same provider.** The client has already waited up to 20 s, so we fall back at once.
- **Timeouts:** connect 3 s, first token 10 s, gap between tokens 15 s, non-streaming call 20 s, whole request 45 s
  (until the first token, for streams).

**Streaming.** We hold back the 200 response until the first chunk that carries content, a tool call or reasoning.
Before that point, any failure falls back invisibly. After it, the client has partial text that another model
cannot continue, so we send one SSE `error` event, then `[DONE]`.

**Chaos header.** The named provider raises a simulated 503 before any network call. It skips retries and the
breaker, moves straight to the next provider, and bypasses the cache so the fallback really runs. The trace
records it as `chaos`. An unknown provider name is ignored.

## 6. Circuit breaker

One per provider.

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> OPEN: 5 failures within 30 s
    OPEN --> HALF_OPEN: 20 s cooldown has passed
    HALF_OPEN --> CLOSED: the probe succeeds
    HALF_OPEN --> OPEN: the probe fails
```

- **Counts as failure:** 5xx, timeouts and connection errors.
- **Does not count:** client 4xx, chaos failures, and 429. A 429 means one model's quota is used up while the
  provider is healthy, so it cools down only that model.
- **HALF_OPEN** admits one probe; other requests skip the provider. A cancelled probe frees the slot.
  Only the probe can close or reopen the breaker; older requests that finish late are ignored.
- **State is in the gateway process's memory.** We run one gateway process, so this is correct and adds no network
  call. With several replicas, each would discover an outage for itself.

## 7. Limits and budgets

**RPM** is a sliding 60 s window in a Redis sorted set, run as one Lua script so concurrent requests cannot
both take the last slot. A fixed window would allow double the limit across a minute boundary.
`Retry-After` is the time until the oldest request leaves the window.

**Budgets** use reserve, then settle:

1. Estimate input tokens (characters ÷ 4) and output tokens (`max_tokens`, or 256 if absent).
2. A Lua script rejects the request if `spent + estimate > budget`; otherwise it adds the estimate.
   Without this reservation, 50 concurrent requests could all pass a check that only one should.
3. Afterwards, add `actual − estimate`, using the provider's reported usage.

We always send `stream_options.include_usage` upstream, and forward the usage chunk only if the client asked for it.
Overspend is limited to the estimation error of requests in flight. Repair calls are charged to the team.
If the gateway process is killed mid-request, that reservation stays until the month ends: we would rather
under-spend than over-spend. Budgets reset on the 1st of each month, IST; `Retry-After` is the time until then.

**If Redis is down, we allow the request** and count it. A limiter outage must not become an LLM outage. The cost
is that limits are not enforced meanwhile.

## 8. Semantic cache

**Scope key.** Only entries with an identical scope are ever compared:

```text
scope_hash = sha256(team_id, route or pinned model, system prompt, all messages before the last,
                    every other setting sent to the provider)
```

`stream` is left out on purpose, so streaming and non-streaming requests share entries.

**Lookup.** Within that scope, a hit needs both of these:

1. **The same meaningful words in the same order.** We drop punctuation, capitals and a short list of filler words
   ("what is", "please", "can you"), then compare. This is an indexed query.
2. **Embedding similarity of at least the threshold** (default 0.95). It is computed only if step 1 found something,
   so a miss costs no embedding time.

**Why similarity alone is not enough.** "Flights from Delhi to Mumbai" and "Flights from Mumbai to Delhi" score 0.996,
higher than most real rephrasings. On our labelled pairs (`scripts/measure_cache.py`), at the default threshold:

| Check | Correct hits | Wrong answers |
|---|---|---|
| Similarity only | 9 of 18 | 5 of 22 |
| Similarity and words | 5 of 18 | 0 of 22 |

We accept fewer hits, because a wrong answer is worse than a miss. The pairs are few and we wrote them ourselves,
so this shows the method works, not that a wrong hit is impossible.

**Skipped when:** tools are present, the question is longer than 500 characters, the last message is not from the
user, temperature is above the team's maximum (default 0), or the chaos or bypass header is set.

**Stored only when:** the response finished with `stop` and passed schema validation if there was a schema.

**No vector index.** The B-tree index on `(team_id, scope_hash)` leaves few rows, so an exact scan is fast. An
approximate index filters after searching and could miss valid entries.

## 9. Guardrails

**PII redaction** replaces matches with `[EMAIL]`, `[PAN]`, `[AADHAAR]` or `[PHONE]`.

- It covers message text, text parts, tool results, and tool-call arguments. Arguments are parsed as JSON and
  redacted value by value, so they stay valid JSON.
- `user` and `metadata` are not forwarded.
- A logging filter applies the same redactor to every log line.
- Redaction is one-way. The model and the client's answer see the placeholder.

**Blocked topics** use a case-insensitive whole-phrase match on user messages. It is predictable and easy to explain,
but blocking `politics` does not catch "who should I vote for?". We tested embedding similarity as a
second check and rejected it: "who should I vote for" scores 0.56 against `politics`, while the harmless
"recommend a healthy lunch" scores 0.58 against `medical advice`, so no single threshold separates them.

**JSON schema**

1. Call the provider without streaming, even if the client asked to stream, because output must be complete to validate.
2. Validate with `jsonschema`.
3. On failure, make one repair call containing the invalid output and the validation error.
4. Still invalid → 502 `schema_validation_failed`.
5. If the client asked to stream, replay the valid result as SSE.

`patternProperties` and remote `$ref`s are refused, and `pattern` has a time limit, because a client-written schema could
otherwise freeze the gateway or make it call internal URLs.

A response that contains tool calls is not a final answer, so it is not validated.

## 10. Provider adapters

```python
class Provider:
    name: str

    async def complete(self, payload: dict, model: str) -> dict: ...
    def stream(self, payload: dict, model: str) -> AsyncGenerator[dict]: ...
```

Payloads and responses are plain OpenAI-shaped dicts. Both providers speak that format, so an adapter handles
only the differences:

| Provider | Difference | Handling |
|---|---|---|
| Groq | Returns 400 for `logprobs`, `top_logprobs`, `logit_bias`, `messages[].name` | Remove them |
| Groq | Structured output does not work with streaming or tools | Streaming: see section 9. Tools: put the schema in the system message |
| Gemini | Gemini 3 models attach thought signatures to tool calls and expect them back | Pass them through to the client |
| Both | Tool history created by one provider may be replayed to the other after a fallback | Remove or fill in provider-specific fields |
| mock | Fixed latency, fake tokens | Exists only if `MOCK_PROVIDER_ENABLED=true`; never listed by `/api/eval/providers` |

**Still to verify with real keys** (Phase 1 was built against a fake upstream), because I found no clear documentation:

- Where the thought signature sits in Gemini's OpenAI-format `tool_calls`. Google documents our placeholder value, and
  that a missing signature is a 400, but shows the field only in its own format.
- Whether Gemini accepts a raw `json_schema` response format.

## 11. Observability, evals, agent

**Traces.** Every request with a valid key makes one trace, including rejected ones. A 401 or a malformed body does
not, because it never reaches the pipeline. The gateway puts it on a bounded in-memory queue
without waiting; a background task does the `XADD`. If the queue is full or Redis fails, the trace is dropped and
counted (`dropped_traces` in `/healthz`). The worker reads with a consumer group and inserts with `ON CONFLICT (request_id) DO NOTHING`, so a
redelivered message cannot create a duplicate. It acknowledges only after the insert.

**Overhead.** `X-Tomato-Overhead-Ms` = total time − time waiting on providers. Headers are sent before a stream ends,
so for streams it is measured at the first token. Retry backoff counts as overhead.

**Retention.** The worker deletes traces and shadow results after 35 days, once a day. That is longer than a month
because the team pages add up this month's spend from traces.

**Prompt promotion** updates `prompts.active_version`. The gateway caches prompts for 10 s, so a promotion is
live within 10 s without a redeploy.

**Evals.** The worker runs 2 prompt versions × 2 models × every case, through the gateway, with no fallback and no
cache. It waits on 429s instead of recording them as wrong answers. Runs are queued in the `eval_runs` table rather than
in Redis: one insert both saves and queues the run, and a restarted worker continues where it stopped.

**Refund agent.** A plain tool-calling loop, at most 6 steps, using the OpenAI SDK. Its team uses `best_quality`,
because that order is fixed: with `cheapest` it changed provider in the middle of a conversation. `issue_refund` re-checks
eligibility in code: the model can request a refund but cannot approve one.

**Shadow traffic.** After responding, the gateway queues a redacted copy for the worker, which calls the candidate
model through the gateway, using the eval runner's key, so the product team does not pay for it. The user never waits
for it. Cache hits, failed requests and requests with tools are not copied. "Same answer" in the report means identical
text, which suits short answers such as labels.

**MCP server.** Two read-only tools, `team_spending` and `platform_health`. It has its own key, `MCP_API_KEY`, because
spending is not public. Days are in Indian time, like the budgets.

## 12. Assumptions

1. **Git:** this folder is its own repository, separate from the one at `~/Desktop`.
2. **No `temperature` sent** is treated as cacheable. Only an explicit value above the limit skips the cache.
3. **Budgets are monthly**, and `budget_inr` in the eval hook means the monthly budget.
4. **Eval teams** default to 60 RPM and ₹20, because that endpoint is public and spends real money. Anyone can create
   many, so together they also share a monthly limit, `EVAL_TEAMS_BUDGET_INR` (₹2000).
5. **Provider names** come from `ENABLED_PROVIDERS`, so the control plane never needs provider keys.
6. **The chaos header is always available.** It affects only the caller's own request.
7. **Config changes, including key revocation, take up to 10 s** to reach the gateway.
8. **Prompts are shared** across teams. Teams own keys, routes, budgets and cache entries.
9. **Admin UI** has one login from env and a signed, `SameSite=Strict` session cookie. No roles.
   Anyone can look at the pages, so that judges need no password; every change needs the login.
10. **Only known request fields are forwarded** (an allowlist in `gateway/schemas.py`). Unknown fields are dropped.
11. **Reasoning effort defaults to `low`** on models that reason, to limit latency and cost. Clients can override it.
    A `max_tokens` below 200 is raised to 200 for them: reasoning counts towards it, and real Groq returned an empty
    answer for `max_tokens: 5`.
12. **The RPM limit is per key**, taken from the team. Requests that it refuses do not count towards it;
    requests refused later, for example for a blocked topic, do.
13. **Token budget** defaults to 5 million a month.
14. **A cache hit reports zero usage**, because no tokens were used.
15. **The agent does not check who owns an order.** Orders are mock data, and there is no customer login. Each visitor
    (IP address) may send 200 messages a day, so that nobody can use up the agent's budget.
16. **Spend on the admin pages comes from traces.** The limit itself is enforced from Redis counters, so the two can
    differ slightly if traces were dropped.
17. **`USD_TO_INR` defaults to 90.** This is a placeholder; set it to the current rate before submission.
