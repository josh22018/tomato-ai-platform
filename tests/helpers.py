from gateway.providers.base import ErrorKind, Provider, ProviderError

ANSWER = {
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
}
CHUNKS = [
    {"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
    {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]},
    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    {"choices": [], "usage": ANSWER["usage"]},
]


def error(kind: ErrorKind, retry_after: float | None = None) -> ProviderError:
    return ProviderError(kind, kind.value, retry_after)


class ScriptedProvider(Provider):
    """Raises the given errors, one per call, then succeeds. Remembers every call."""

    def __init__(self, name: str, errors: list[ProviderError] | None = None):
        self.name = name
        self.errors = list(errors or [])
        self.calls: list[str] = []
        self.payloads: list[dict] = []
        self.fail_after_chunks: int | None = None

    def _next_call(self, payload: dict, model: str) -> None:
        self.calls.append(model)
        self.payloads.append(payload)
        if self.errors:
            raise self.errors.pop(0)

    async def complete(self, payload: dict, model: str) -> dict:
        self._next_call(payload, model)
        return dict(ANSWER)

    async def stream(self, payload: dict, model: str):
        self._next_call(payload, model)
        for index, chunk in enumerate(CHUNKS):
            if index == self.fail_after_chunks:
                raise error(ErrorKind.UNAVAILABLE)
            yield dict(chunk)
