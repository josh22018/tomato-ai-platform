"""The gateway: POST /v1/chat/completions."""

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field

import httpx
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.auth import TeamContext, authenticate
from gateway.breaker import Admission
from gateway.dispatcher import Attempt, Dispatcher, StartedStream
from gateway.providers.base import Provider, ProviderError
from gateway.providers.gemini import GeminiProvider
from gateway.providers.groq import GroqProvider
from gateway.providers.mock import MockProvider
from gateway.routing import choose_models
from gateway.schemas import ChatRequest
from shared.config import Settings, settings
from shared.errors import ApiError, install_error_handlers
from shared.pricing import MODELS, cost_inr
from shared.redactor import configure_logging

logger = logging.getLogger("gateway")


@dataclass
class RequestRecord:
    """Everything we know about one request. Logged now; becomes the trace in Phase 3."""

    team: str
    started: float  # when the request arrived, before authentication
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    route: str = ""
    model: str = ""
    attempts: list[Attempt] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    status: str = "ok"

    def overhead_ms(self) -> float:
        """Time so far that was not spent waiting for a provider."""
        total_ms = (time.monotonic() - self.started) * 1000
        return round(total_ms - sum(attempt.latency_ms for attempt in self.attempts), 1)

    def response_headers(self) -> dict[str, str]:
        return {
            "X-Tomato-Request-Id": self.request_id,
            "X-Tomato-Provider": MODELS[self.model].provider,
            "X-Tomato-Model": self.model,
            "X-Tomato-Overhead-Ms": str(self.overhead_ms()),
        }

    def log(self) -> None:
        input_tokens = self.usage.get("prompt_tokens", 0)
        output_tokens = self.usage.get("completion_tokens", 0)
        line = {
            "request_id": self.request_id,
            "team": self.team,
            "route": self.route,
            "model": self.model,
            "status": self.status,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_inr": round(cost_inr(self.model, input_tokens, output_tokens), 6) if self.model else 0,
            "total_ms": round((time.monotonic() - self.started) * 1000, 1),
            "attempts": [asdict(attempt) for attempt in self.attempts],
        }
        logger.info(json.dumps(line))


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


@asynccontextmanager
async def lifespan(app: FastAPI):
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
    async with httpx.AsyncClient(limits=limits) as http_client:
        app.state.dispatcher = Dispatcher(build_providers(settings, http_client))
        yield


configure_logging()
app = FastAPI(title="Tomato LLM gateway", lifespan=lifespan)
install_error_handlers(app)
app.add_middleware(ArrivalTimeMiddleware)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/v1/chat/completions")
async def chat_completions(
    body: ChatRequest,
    request: Request,
    team: TeamContext = Depends(authenticate),
    x_tomato_chaos: str = Header(default=""),
):
    dispatcher: Dispatcher = request.app.state.dispatcher
    record = RequestRecord(team=team.team_name, started=request.state.arrived_at)
    payload = body.to_provider_payload()  # PII is removed here
    chaos_provider = parse_chaos_header(x_tomato_chaos)
    record.route, models = choose_models(
        body.model,
        team.routes,
        payload,
        bool(body.stream),
        dispatcher.latencies,
        available_providers=set(dispatcher.providers),
    )

    try:
        if body.stream:
            record.model, stream = await dispatcher.start_stream(
                payload, models, chaos_provider, record.attempts
            )
            return StreamingResponse(
                send_stream(dispatcher, stream, record, body.wants_usage_chunk()),
                media_type="text/event-stream",
                headers={**record.response_headers(), "Cache-Control": "no-cache"},
            )

        record.model, response = await dispatcher.complete(payload, models, chaos_provider, record.attempts)
    except ApiError as error:
        record.status = error.code
        record.log()
        raise

    record.usage = response.get("usage") or {}
    record.log()
    add_standard_fields(response, record, "chat.completion")
    return JSONResponse(response, headers=record.response_headers())


async def send_stream(
    dispatcher: Dispatcher, stream: StartedStream, record: RequestRecord, client_wants_usage: bool
):
    """Yields server-sent events. The 200 status is already sent, so an error becomes an event."""
    record.status = "client_disconnected"  # replaced below unless we are cancelled
    try:
        for chunk in stream.first_chunks:
            if event := chunk_to_event(chunk, record, client_wants_usage):
                yield event
        async for chunk in stream.remaining_chunks:
            if event := chunk_to_event(chunk, record, client_wants_usage):
                yield event
        record.status = "ok"
        yield "data: [DONE]\n\n"
    except ProviderError as error:
        logger.warning("stream failed after the first token: %s", error.message)
        dispatcher.breakers[MODELS[record.model].provider].record_failure(Admission.NORMAL)
        record.status = "stream_interrupted"
        message = "The provider failed while streaming. The answer is incomplete."
        yield to_event(ApiError(502, message, "api_error", "stream_interrupted").body())
        yield "data: [DONE]\n\n"
    finally:
        await stream.remaining_chunks.aclose()  # also closes the connection to the provider
        record.log()


def chunk_to_event(chunk: dict, record: RequestRecord, client_wants_usage: bool) -> str | None:
    """Notes the usage, then formats the chunk. Returns None for a usage chunk nobody asked for."""
    if chunk.get("usage"):
        record.usage = chunk["usage"]
        if not client_wants_usage:
            chunk = {key: value for key, value in chunk.items() if key != "usage"}
            if not chunk.get("choices"):
                return None
    add_standard_fields(chunk, record, "chat.completion.chunk")
    return to_event(chunk)


def add_standard_fields(body: dict, record: RequestRecord, object_type: str) -> None:
    body["id"] = f"chatcmpl-{record.request_id}"
    body["object"] = object_type
    body["model"] = record.model
    body.setdefault("created", int(time.time()))


def to_event(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def parse_chaos_header(value: str) -> str | None:
    """'fail-provider=groq' -> 'groq'. Anything else is ignored."""
    action, _, provider = value.partition("=")
    return provider.strip().lower() if action.strip().lower() == "fail-provider" else None
