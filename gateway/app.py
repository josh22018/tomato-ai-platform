"""The gateway: POST /v1/chat/completions."""

import gc
import json
import logging
import random
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from gateway.auth import TeamContext, authenticate
from gateway.background import run_in_background, wait_for_background_work
from gateway.breaker import Admission
from gateway.cache import CachedAnswer, SemanticCache, build_cache_key
from gateway.dispatcher import Dispatcher, StartedStream
from gateway.guardrails import add_repair_request, check_blocked_topics, check_output, read_output_schema
from gateway.limits import ALL_EVAL_TEAMS, NO_TOKEN_LIMIT, Limiter
from gateway.prompts import PromptStore, render_prompt
from gateway.providers.base import Provider, ProviderError
from gateway.providers.gemini import GeminiProvider
from gateway.providers.groq import GroqProvider
from gateway.providers.mock import MockProvider
from gateway.record import RequestRecord
from gateway.responses import (
    add_standard_fields,
    chunk_to_event,
    first_choice,
    response_to_chunks,
    text_response,
    to_event,
)
from gateway.routing import choose_models, estimate_tokens
from gateway.schemas import ChatRequest, Message
from gateway.traces import TraceSender
from shared.config import Settings, settings
from shared.errors import ApiError, install_error_handlers
from shared.pricing import MODELS, cost_inr
from shared.redactor import configure_logging, redact_text

logger = logging.getLogger("gateway")

SSE_HEADERS = {"Cache-Control": "no-cache"}


class ArrivalTimeMiddleware:
    """Notes when a request arrives, so our reported overhead includes parsing and authentication."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope.setdefault("state", {})["arrived_at"] = time.monotonic()
        await self.app(scope, receive, send)


def build_providers(config: Settings, http_client: httpx.AsyncClient) -> dict[str, Provider]:
    providers: dict[str, Provider] = {}
    for name in config.provider_names():
        if name == "groq":
            providers[name] = GroqProvider(config.groq_base_url, config.groq_api_key, http_client)
        elif name == "gemini":
            providers[name] = GeminiProvider(config.gemini_base_url, config.gemini_api_key, http_client)
        else:
            raise ValueError(f"Unknown provider in ENABLED_PROVIDERS: {name}")
    if config.mock_provider_enabled:
        providers["mock"] = MockProvider()
    return providers


def connect_to_redis(url: str) -> Redis:
    # Give up quickly and never retry: if Redis is down, requests continue without limits.
    return Redis.from_url(
        url,
        decode_responses=True,
        socket_timeout=0.5,
        socket_connect_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
    redis = connect_to_redis(settings.redis_url)
    async with httpx.AsyncClient(limits=limits) as http_client:
        app.state.dispatcher = Dispatcher(build_providers(settings, http_client))
        app.state.limiter = Limiter(redis)
        app.state.cache = SemanticCache()
        app.state.prompts = PromptStore()
        app.state.traces = TraceSender(redis)
        app.state.traces.start()
        # The garbage collector pauses every open stream while it runs. Freezing what was loaded at
        # startup means that it only scans objects from requests. Before, one pause took about 100 ms.
        gc.collect()
        gc.freeze()
        yield
        await wait_for_background_work()
        await app.state.traces.stop()
    await redis.aclose()


configure_logging()
app = FastAPI(title="Tomato LLM gateway", lifespan=lifespan)
install_error_handlers(app)
app.add_middleware(ArrivalTimeMiddleware)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "dropped_traces": app.state.traces.dropped}


@app.post("/v1/chat/completions")
async def chat_completions(
    body: ChatRequest,
    request: Request,
    team: TeamContext = Depends(authenticate),
    x_tomato_chaos: str = Header(default=""),
    x_tomato_cache: str = Header(default=""),
    x_tomato_no_fallback: str = Header(default=""),
):
    record = RequestRecord(team=team, started=request.state.arrived_at)
    chaos_provider = parse_chaos_header(x_tomato_chaos)
    # A chaos request must really exercise fallback, so it never uses the cache.
    use_cache = team.cache_enabled and chaos_provider is None and x_tomato_cache.lower() != "bypass"
    try:
        return await answer_request(
            body, record, chaos_provider, use_cache, allow_fallback=x_tomato_no_fallback.lower() != "true"
        )
    except Exception as error:
        is_known = isinstance(error, ApiError)
        record.status = error.code if is_known else "internal_error"
        record.status_code = error.status_code if is_known else 500
        run_in_background(finish(record))
        raise


async def answer_request(
    body: ChatRequest,
    record: RequestRecord,
    chaos_provider: str | None,
    use_cache: bool,
    allow_fallback: bool,
) -> Response:
    """The hot path. The steps are in the order given in SPEC section 3."""
    team = record.team
    dispatcher: Dispatcher = app.state.dispatcher
    limiter: Limiter = app.state.limiter
    cache: SemanticCache = app.state.cache

    # 1. Limits and guardrails, cheapest first.
    await limiter.check_rpm(team.key_id, team.rpm_limit)
    if body.prompt:
        version = await app.state.prompts.get(body.prompt.id, body.prompt.version)
        system_text = render_prompt(version.template, body.prompt.variables)
        body.messages.insert(0, Message(role="system", content=system_text))
        record.prompt = f"{body.prompt.id} v{version.version}"
    payload = body.to_provider_payload()  # PII is removed here
    record.note_question(payload)
    record.payload = payload
    check_blocked_topics(payload["messages"], team.blocked_topics)
    schema = read_output_schema(payload)

    # 2. Routing, which also tells us what the request will probably cost.
    record.route, models = choose_models(
        body.model,
        team.routes,
        payload,
        bool(body.stream),
        dispatcher.latencies,
        available_providers=set(dispatcher.providers),
    )
    if not allow_fallback:
        models = models[:1]
    record.estimated_input_tokens, estimated_output_tokens = estimate_tokens(payload)
    estimated_inr = (
        cost_inr(models[0], record.estimated_input_tokens, estimated_output_tokens) if models else 0
    )
    estimated_tokens = record.estimated_input_tokens + estimated_output_tokens
    budgets = [(team.team_id, team.budget_inr, team.budget_tokens)]
    if team.is_eval:
        budgets.append((ALL_EVAL_TEAMS, settings.eval_teams_budget_inr, NO_TOKEN_LIMIT))
    for budget in budgets:
        # If the second one is refused, finish() gives the first one back.
        record.reservations.append(await limiter.reserve_budget(*budget, estimated_inr, estimated_tokens))

    # 3. Cache.
    if use_cache:
        is_pinned_model = body.model in MODELS and body.model not in team.routes
        target = f"model:{body.model}" if is_pinned_model else f"route:{record.route}"
        record.cache_key = build_cache_key(team.team_id, target, payload, team.cache_max_temperature)
    if record.cache_key:
        cached = await cache.find(record.cache_key, team.cache_threshold)
        record.cache_status = "hit" if cached else "miss"
        if cached:
            record.model = cached.model
            run_in_background(finish(record))
            return build_response(text_response(cached.text), record, body)

    # 4. The provider call.
    if schema:
        response = await complete_with_schema(dispatcher, payload, models, chaos_provider, schema, record)
    elif body.stream:
        record.model, stream = await dispatcher.start_stream(payload, models, chaos_provider, record.attempts)
        record.note_first_token()
        events = send_stream(dispatcher, stream, record, body.wants_usage_chunk())
        headers = {**record.response_headers(), **SSE_HEADERS}
        return StreamingResponse(events, media_type="text/event-stream", headers=headers)
    else:
        record.model, response = await dispatcher.complete(payload, models, chaos_provider, record.attempts)
        record.note_response(response)

    run_in_background(finish(record))
    return build_response(response, record, body)


async def complete_with_schema(
    dispatcher: Dispatcher,
    payload: dict,
    models: list[str],
    chaos_provider: str | None,
    schema: dict,
    record: RequestRecord,
) -> dict:
    """Checks the answer against the schema, and asks the model once to repair it if it is wrong."""
    for is_last_try in (False, True):
        record.model, response = await dispatcher.complete(payload, models, chaos_provider, record.attempts)
        record.note_response(response)
        message = first_choice(response).get("message") or {}
        if message.get("tool_calls"):
            return response  # not a final answer yet

        json_text, problem = check_output(record.answer_text, schema)
        if problem is None:
            message["content"] = record.answer_text = json_text
            return response
        if not is_last_try:
            payload = add_repair_request(payload, record.answer_text, problem)

    message = f"The model's answer did not match the JSON schema, even after one repair. {problem}"
    raise ApiError(502, message, "api_error", "schema_validation_failed")


def build_response(response: dict, record: RequestRecord, body: ChatRequest) -> Response:
    """Sends a complete answer, as one JSON body or replayed as a stream."""
    if not body.stream:
        full = add_standard_fields(response, record.request_id, record.model, "chat.completion")
        return JSONResponse(full, headers=record.response_headers())

    events = [
        chunk_to_event(chunk, record.request_id, record.model, body.wants_usage_chunk())
        for chunk in response_to_chunks(response)
    ]
    text = "".join(event for event in events if event) + "data: [DONE]\n\n"
    headers = {**record.response_headers(), **SSE_HEADERS}
    return Response(text, media_type="text/event-stream", headers=headers)


async def send_stream(
    dispatcher: Dispatcher, stream: StartedStream, record: RequestRecord, client_wants_usage: bool
):
    """Yields server-sent events. The 200 status is already sent, so an error becomes an event."""

    async def all_chunks():
        for chunk in stream.first_chunks:
            yield chunk
        async for chunk in stream.remaining_chunks:
            yield chunk

    # Replaced below unless we are cancelled. 499 is the usual code for "client closed the connection".
    record.status, record.status_code = "client_disconnected", 499
    try:
        async for chunk in all_chunks():
            record.note_chunk(chunk)
            if event := chunk_to_event(chunk, record.request_id, record.model, client_wants_usage):
                yield event
        record.status, record.status_code = "ok", 200
        yield "data: [DONE]\n\n"
    except ProviderError as error:
        logger.warning("stream failed after the first token: %s", error.message)
        dispatcher.breakers[MODELS[record.model].provider].record_failure(Admission.NORMAL)
        record.status, record.status_code = "stream_interrupted", 502
        message = "The provider failed while streaming. The answer is incomplete."
        yield to_event(ApiError(502, message, "api_error", "stream_interrupted").body())
        yield "data: [DONE]\n\n"
    finally:
        # If the client left, this function is being cancelled and any await here would fail.
        record.add_usage(record.stream_usage)
        run_in_background(finish(record, stream))


async def finish(record: RequestRecord, stream: StartedStream | None = None) -> None:
    """Runs after the response: close the connection, settle the budget, send the trace, fill the cache."""
    record.note_end()
    if stream:
        await stream.remaining_chunks.aclose()
    for reservation in record.reservations:
        tokens = record.input_tokens + record.output_tokens
        await app.state.limiter.settle_budget(reservation, record.cost_inr, tokens)

    trace = record.to_trace()
    app.state.traces.send(trace)
    logger.info(json.dumps(trace))
    if wants_shadow(record):
        app.state.traces.send_shadow_job(build_shadow_job(record))

    is_complete_answer = record.status == "ok" and record.finish_reason == "stop" and record.answer_text
    if record.cache_status == "miss" and is_complete_answer:
        answer = CachedAnswer(record.answer_text, record.model)
        await app.state.cache.store(record.cache_key, answer, record.team.cache_ttl_seconds)


def wants_shadow(record: RequestRecord) -> bool:
    """Should a copy of this request go to the route's candidate model?"""
    policy = record.team.routes.get(record.route)
    if policy is None or policy.shadow_model in (None, record.model):
        return False
    # Tool calls are left out: the candidate would need tool results that only the client can produce.
    was_answered = record.status == "ok" and record.cache_status != "hit" and record.answer_text
    return bool(
        was_answered and not record.payload.get("tools") and random.random() * 100 < policy.shadow_percent
    )


def build_shadow_job(record: RequestRecord) -> dict:
    return {
        "request_id": record.request_id,
        "team_id": record.team.team_id,
        "route": record.route,
        "payload": record.payload,
        "question": record.preview,
        "live_model": record.model,
        "live_answer": redact_text(record.answer_text).replace("\0", ""),
        "live_latency_ms": record.latency_ms,
        "live_cost_inr": round(record.cost_inr, 6),
        "shadow_model": record.team.routes[record.route].shadow_model,
    }


def parse_chaos_header(value: str) -> str | None:
    """'fail-provider=groq' -> 'groq'. Anything else is ignored."""
    action, _, provider = value.partition("=")
    return provider.strip().lower() if action.strip().lower() == "fail-provider" else None
