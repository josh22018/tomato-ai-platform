# How it works

Notes for the code walkthrough, one section per phase.

## Phase 1: gateway, routing, resilience

**Follow one request through the code**

1. `gateway/app.py` `ArrivalTimeMiddleware` notes the arrival time. Overhead is measured from here.
2. `gateway/auth.py` `authenticate` hashes the key with SHA-256 and finds the team. Results are kept for 10 s.
3. `gateway/schemas.py` `to_provider_payload` keeps only allowed fields and redacts PII. From here on, no code
   has the original text.
4. `gateway/routing.py` `choose_models` returns an ordered list of models. It makes no network calls.
5. `gateway/dispatcher.py` `_call_with_fallback` walks that list; `_call_with_retry` handles one model.
6. `gateway/providers/` sends the call and turns every failure into an `ErrorKind`.
7. `gateway/app.py` returns JSON, or `send_stream` yields server-sent events. Then the request is logged.

**What each failure does**

| Failure | Retry same model? | Next | Counts for breaker? |
|---|---|---|---|
| 5xx, cannot connect | once, after a random wait | next provider | yes |
| Timeout | no, the client already waited | next provider | yes |
| 429 | only if Retry-After is 1 s or less | next model; this one cools down | no |
| 401, 402 (no credit) | no | next provider | no |
| 403, 404, 413, broken tool call | no | next model | no |
| Other 400 | no | next provider; if nobody answers, the client gets the 400 | no |
| Chaos header | no | next provider | no |

**Questions I should expect**

- *Why can't a stream fall back after the first token?* The client already has half an answer, and another model
  would write a different one. `read_until_first_output` therefore waits for real output before we send the 200.
- *Why is chaos handled in the dispatcher?* It returns before the breaker code runs, so it cannot affect anyone else.
- *Why does HALF_OPEN allow one probe?* If the provider is still down, only one user pays for finding out.
  `admit()` tells each request whether it is the probe, so an older request finishing late cannot change the state.
- *What if every model is rate limited?* If one is ready within 5 s we wait and try again; otherwise 503 with the
  real wait in `Retry-After`.
- *What do bad API keys cost?* One database query per key every 10 s. Random, different keys still cost one each.
- *What happens to requests during a deploy?* Caddy retries connecting for up to 15 s. Streams already running are cut.
- *Why no locks in the breaker?* asyncio runs one task at a time, and its methods never `await`.
- *Why one gateway process?* Breaker and latency state live in its memory. More processes would need Redis for that.
- *How do I know the redactor is fast enough?* It runs on the event loop, so a slow pattern would freeze every
  request. Every pattern has a maximum match length, and a test runs each on 1 MB of awkward text.
- *Who rejects huge bodies?* Caddy, above 1 MB, before they reach Python.
- *Why does the control plane not have provider keys?* It never calls providers, so a bug there cannot leak them.

**Tests.** `tests/fake_upstream.py` imitates both providers, so the full stack runs without keys or cost.
`tests/test_contract.py` uses the real OpenAI SDK and can also be pointed at the live URL.

## Phase 2: limits, guardrails, cache

**The order of steps** is in `answer_request` in `gateway/app.py`: RPM, redaction, blocked topics, routing, budget
reservation, cache, provider. `finish` runs after the response: settle the budget, store the answer, log.

**Limits** (`gateway/limits.py`)

- *Why Lua?* Redis runs a script without interruption. With separate "read" and "write" calls, 50 requests could all
  read "1 slot left" and all take it. `tests/test_limits.py` sends 50 at once and exactly 10 pass.
- *Why reserve before the call?* The real cost is known only afterwards. We hold an estimate, then replace it with
  the provider's reported usage. Failed and cached requests settle to 0.
- *Why whole millionths of a rupee?* Adding decimals such as 0.1 many times drifts. Whole numbers do not.
- *What if the client leaves mid-stream?* The provider's usage never arrives, so we charge an estimate from the text
  received and mark it `usage_estimated`.
- *What if Redis is down?* Requests are allowed, and a warning is logged.

**Guardrails** (`gateway/guardrails.py`)

- `check_output` returns the problem as text, and that text goes into the repair request, so the model knows what to fix.
- Both calls of a repaired request are charged.
- The JSON schema is written by the client, so it is untrusted: patterns have a time limit and remote references are
  not downloaded.

**Cache** (`gateway/cache.py`)

- *Why check words as well as similarity?* Swapping "Delhi" and "Mumbai" scores 0.996. See SPEC section 8.
- *Why check words first?* It is an indexed query. Computing the embedding for every question made p95 overhead
  338 ms with 50 requests at once; checking words first made it 9 ms.
- *Can two users with different phone numbers share an answer?* Yes, safely: both questions became `[PHONE]` before
  the model saw them, so the answer cannot depend on the number.
- *What still can go wrong?* An answer that changes with time ("is it raining?") stays cached until its TTL ends.

## Phase 3: tracing, evals, agent

**The path of a trace**

1. `gateway/record.py` collects facts during the request; `to_trace` turns them into one JSON object.
2. `gateway/traces.py` `send` puts it on an in-memory queue. It is not `async`, so it cannot wait.
3. A background task moves it to a Redis stream.
4. `worker/trace_consumer.py` reads up to 100 at a time, inserts them, then acknowledges them.
5. `control_plane/dashboard.py` runs four SQL queries over the `traces` table.

- *What if the worker is down?* Traces wait in Redis. I killed it, sent 20 requests, and all 20 arrived after a restart.
- *What if it crashes after the insert but before the acknowledgement?* It reads the same traces again, and
  `ON CONFLICT DO NOTHING` ignores the copies.
- *What if Redis is down?* Traces are dropped and counted. A missing trace is better than a failed request.
- *Why does latency count only successful requests?* A refused request takes 1 ms and would hide a slow provider.

**Prompts.** A version is never edited, so an old trace still shows what was really used. Promoting changes one number,
and the gateway re-reads it every 10 s.

**Evals** (`worker/eval_runner.py`). Calls go through the gateway with fallback and cache off, because we must measure
exactly the model we name. Each model gets one call at a time, to respect small rate limits.

**Agent** (`agent/`)

- *What stops the model from refunding anything?* `issue_refund` runs the rules again in code, and the database allows
  one refund per order. The prompt is not a security measure.
- *Can a user fake a tool result?* No. The API accepts only `user` and `assistant` text.
- *Why does the agent have its own team?* It is an ordinary client: its own key, limits, budget and traces.

## Phase 4: admin pages, load test, shadow traffic

**Admin pages** (`control_plane/teams.py`). Plain HTML forms that write to Postgres. The gateway caches teams for 10 s, so
it picks up a change by itself; the two services never call each other.

- *Why is a new key shown only once?* We store only its hash.
- *Why must a route have two providers?* With one, there is nothing to fall back to.

**What the load test found**

| Problem | Fix |
|---|---|
| 50 requests with a new key made 50 identical database lookups | `load_team_once`: one looks it up, the others wait for it |
| An identical question was still embedded, which is slow CPU work | Compare the text first (`gateway/cache.py`) |
| The garbage collector stopped everything for about 100 ms | `gc.freeze()` after startup |
| SQLAlchemy kept closing and reopening connections | A fixed pool of 20 |

**Shadow traffic**

1. After the answer is sent, `wants_shadow` in `gateway/app.py` picks a percentage of requests.
2. A redacted copy goes through the same queue as traces, to its own Redis stream.
3. `worker/shadow.py` asks the candidate model and stores both answers side by side.

- *Can it slow down a user?* No. It starts after the response, and it is dropped if the queue is full.
- *Who pays?* The `eval-runner` team, so an experiment cannot use up a product team's budget.

## After Phase 4: crash tests and deployment

**What happens to an eval run in a crash?** I tested both cases with 120 answers:

| Interruption | Result |
|---|---|
| Worker killed after 31 answers | All 120 stored once. The 2 calls that were in flight were made again |
| Postgres restarted after 35 answers | All 120 stored once |

The Postgres test found a bug: the worker skipped 3 traces, because it took "the database is restarting" for "this
trace is bad". Now it skips a trace only for errors about the data (`BAD_ROW_ERRORS` in `worker/trace_consumer.py`) and
reads the others again.

**Cost of one eval run.** 30 cases x 2 versions = 60 calls per model. If your Groq limit is 100 requests a day per
model, that is one run a day.

**Cleanup** (`worker/cleanup.py`) runs when the worker starts, then once a day.

## Review before going live

| Problem | Why it mattered | Fix |
|---|---|---|
| A 403 for one model marked its whole provider as failed | Google restricts `gemini-2.5-flash-lite`. With a new account, a Groq outage would have given 503 | 403 skips only that model; added `gemini-3.5-flash-lite` |
| A 400 went straight to the client | If Gemini refuses a tool call made by Groq, the refund agent breaks in the middle of a chat | Ask another provider first |
| Anyone can create eval teams, each with a new budget | Unlimited spending with our keys | A shared monthly limit for all of them |
| The agent page has no login | One visitor could use up its monthly budget | 200 messages a day for each visitor |
| Gemini 3.8 Flash doubles in price on 1 January | Budgets would count half of the real cost | The date is in `shared/pricing.py` |

- *Can a visitor fake the address in `X-Forwarded-For`?* No. Caddy replaces it with the real one. I tested that.

## MCP server

`mcp_server/app.py` is one file: two SQL queries, two tools and a key check. The library handles the protocol.

- *What is MCP?* A standard way to give an AI assistant tools. The assistant reads each tool's description, decides which
  one to call, and we run the SQL. The model never writes SQL itself.
- *Can it change anything?* No. Both tools only run a fixed `SELECT`.

## First test with real Groq (27 Dec)

- Worked without changes: plain and streamed answers, usage in streams, tool calls, JSON schema, fallback, and the agent.
- `max_tokens: 5` gave an empty answer, because reasoning used up the limit. We now raise small limits to 200.
- The account's limit is 100 requests a day per model. One eval run needs 60 per model.
- An account without credit answers 402. We treated that as the client's mistake; now it means "try the next provider".
