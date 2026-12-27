"""The common provider interface, and the HTTP code shared by OpenAI-compatible providers."""

import json
from collections.abc import AsyncGenerator
from enum import Enum

import httpx

CONNECT_TIMEOUT_SECONDS = 3
COMPLETE_TIMEOUT_SECONDS = 20
BETWEEN_TOKENS_TIMEOUT_SECONDS = 15
MIN_OUTPUT_TOKENS = 200


class ErrorKind(Enum):
    """Why a call failed. The dispatcher decides what to do next from this alone."""

    UNAVAILABLE = "unavailable"  # 5xx or connection error: retry, then next provider
    TIMEOUT = "timeout"  # already waited long enough: next provider
    RATE_LIMITED = "rate_limited"  # 429: this model's quota is used up, next model
    MODEL_REJECTED = "model_rejected"  # this model cannot serve the request, next model
    MISCONFIGURED = "misconfigured"  # our key is wrong or has no credit: next provider
    BAD_REQUEST = "bad_request"  # refused as invalid: ask another provider before blaming the client


class ProviderError(Exception):
    def __init__(self, kind: ErrorKind, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after = retry_after


class Provider:
    """What the dispatcher needs from a provider. Payloads and responses are OpenAI-shaped dicts."""

    name: str

    async def complete(self, payload: dict, model: str) -> dict:
        raise NotImplementedError

    def stream(self, payload: dict, model: str) -> AsyncGenerator[dict]:
        raise NotImplementedError


class OpenAICompatibleProvider(Provider):
    def __init__(self, base_url: str, api_key: str, http_client: httpx.AsyncClient):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.http_client = http_client

    def adapt_payload(self, payload: dict) -> dict:
        """Each provider overrides this to handle its differences from OpenAI."""
        return payload

    def classify_error(self, status_code: int, error: dict) -> ErrorKind:
        if status_code == 429:
            return ErrorKind.RATE_LIMITED
        if status_code in (401, 402):  # 402: our account has no credit left
            return ErrorKind.MISCONFIGURED
        # 403: our account may not use this model. 404: it was retired. 413: the prompt is too long for it.
        if status_code in (403, 404, 413):
            return ErrorKind.MODEL_REJECTED
        if status_code >= 500 or status_code == 408:
            return ErrorKind.UNAVAILABLE
        return ErrorKind.BAD_REQUEST

    async def complete(self, payload: dict, model: str) -> dict:
        body = self.adapt_payload({**payload, "model": model})
        timeout = httpx.Timeout(COMPLETE_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
        try:
            response = await self.http_client.post(self.url, json=body, headers=self.headers, timeout=timeout)
            self._raise_for_status(response)
            return response.json()
        except httpx.HTTPError as error:
            raise self._connection_error(error) from error
        except json.JSONDecodeError as error:
            raise ProviderError(ErrorKind.UNAVAILABLE, f"{self.name} returned invalid JSON") from error

    async def stream(self, payload: dict, model: str) -> AsyncGenerator[dict]:
        body = self.adapt_payload(
            {**payload, "model": model, "stream": True, "stream_options": {"include_usage": True}}
        )
        timeout = httpx.Timeout(BETWEEN_TOKENS_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
        finished = False
        try:
            async with self.http_client.stream(
                "POST", self.url, json=body, headers=self.headers, timeout=timeout
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                self._raise_for_status(response)

                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        return
                    chunk = json.loads(data)
                    if "error" in chunk:
                        raise ProviderError(ErrorKind.UNAVAILABLE, f"{self.name} failed while streaming")
                    if any(choice.get("finish_reason") for choice in chunk.get("choices") or []):
                        finished = True
                    yield chunk
        except httpx.HTTPError as error:
            raise self._connection_error(error) from error
        except json.JSONDecodeError as error:
            raise ProviderError(ErrorKind.UNAVAILABLE, f"{self.name} sent an invalid chunk") from error
        if not finished:
            raise ProviderError(ErrorKind.UNAVAILABLE, f"{self.name} closed the stream early")

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code == 200:
            return
        error = read_error(response)
        message = str(error.get("message") or f"HTTP {response.status_code}")
        raise ProviderError(
            self.classify_error(response.status_code, error),
            f"{self.name}: {message}",
            retry_after=read_retry_after(response),
        )

    def _connection_error(self, error: httpx.HTTPError) -> ProviderError:
        kind = ErrorKind.TIMEOUT if isinstance(error, httpx.TimeoutException) else ErrorKind.UNAVAILABLE
        return ProviderError(kind, f"{self.name}: {type(error).__name__}")


def leave_room_for_reasoning(payload: dict) -> dict:
    """A reasoning model thinks first, and that counts towards the limit. With max_tokens=5, Groq returned
    an empty answer. So we raise a very small limit: a slightly longer answer is better than none."""
    limits = {name: payload[name] for name in ("max_tokens", "max_completion_tokens") if payload.get(name)}
    return {**payload, **{name: max(limit, MIN_OUTPUT_TOKENS) for name, limit in limits.items()}}


def read_error(response: httpx.Response) -> dict:
    """The `error` object from a failed response. Gemini sometimes wraps it in a list."""
    try:
        body = response.json()
    except json.JSONDecodeError:
        return {}
    if isinstance(body, list) and body:
        body = body[0]
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def read_retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None
