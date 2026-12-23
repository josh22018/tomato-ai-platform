"""Load test: 50 concurrent streams against the mock provider.

The stack must run with MOCK_PROVIDER_ENABLED=true and EVAL_HOOKS_ENABLED=true, then:
    uv run python -m loadtest.run http://localhost
"""

import asyncio
import gc
import statistics
import sys
import time
from dataclasses import dataclass

import httpx

CONCURRENT_STREAMS = 50
REQUESTS = 1000
WARM_UP_REQUESTS = 100  # opens the connections; not counted
MOCK_FIRST_TOKEN_MS = 200  # the same as in gateway/providers/mock.py
QUESTION = "How long is the delivery to street {number}?"


@dataclass
class Sample:
    ok: bool
    overhead_ms: float  # measured by the gateway: total time minus time waiting for the provider
    first_token_ms: float  # measured here
    total_ms: float


async def stream_once(client: httpx.AsyncClient, number: int, headers: dict) -> Sample:
    body = {
        "model": "mock-model",
        "stream": True,
        "messages": [{"role": "user", "content": QUESTION.format(number=number)}],
    }
    started = time.monotonic()
    first_token_ms, last_line = 0.0, ""
    async with client.stream("POST", "/v1/chat/completions", json=body, headers=headers) as response:
        async for line in response.aiter_lines():
            if line:
                first_token_ms = first_token_ms or (time.monotonic() - started) * 1000
                last_line = line
        ok = response.status_code == 200 and last_line == "data: [DONE]"
        overhead_ms = float(response.headers.get("x-tomato-overhead-ms", 0))
    return Sample(ok, overhead_ms, first_token_ms, (time.monotonic() - started) * 1000)


async def run_test(client: httpx.AsyncClient, headers: dict, count: int) -> tuple[list[Sample], float]:
    """Keeps exactly 50 streams open until all requests are done."""
    numbers = iter(range(count))
    samples = []

    async def one_user() -> None:
        for number in numbers:
            samples.append(await stream_once(client, number, headers))

    started = time.monotonic()
    await asyncio.gather(*[one_user() for _ in range(CONCURRENT_STREAMS)])
    return samples, time.monotonic() - started


def percentiles(values: list[float]) -> str:
    cuts = statistics.quantiles(values, n=100)
    return f"{cuts[49]:6.1f} | {cuts[94]:6.1f} | {cuts[98]:6.1f}"


async def main(base_url: str) -> None:
    limits = httpx.Limits(max_connections=CONCURRENT_STREAMS)
    async with httpx.AsyncClient(base_url=base_url, limits=limits, timeout=30) as client:
        team = await client.post("/api/eval/team", json={"rpm": 1_000_000})
        key = {"Authorization": f"Bearer {team.json()['api_key']}"}

        cache_off = {**key, "X-Tomato-Cache": "bypass"}
        warm_up_team = await client.post("/api/eval/team", json={"rpm": 1_000_000})
        warm_up_key = {"Authorization": f"Bearer {warm_up_team.json()['api_key']}"}
        await run_test(client, warm_up_key, WARM_UP_REQUESTS)

        print(f"{CONCURRENT_STREAMS} concurrent streams, {REQUESTS} requests per test. Times in ms.\n")
        print("| Test | Failed | Requests/s | Measured | p50 | p95 | p99 |")
        print("|---|---|---|---|---|---|---|")
        tests = [("Cache off", cache_off), ("Cache on, all misses", key), ("Cache on, all hits", key)]
        for name, headers in tests:
            samples, seconds = await run_test(client, headers, REQUESTS)
            failed = sum(not sample.ok for sample in samples)
            rate = len(samples) / seconds
            mock_ms = 0 if name.endswith("hits") else MOCK_FIRST_TOKEN_MS
            overhead = percentiles([sample.overhead_ms for sample in samples])
            added = percentiles([sample.first_token_ms - mock_ms for sample in samples])
            print(
                f"| {name} | {failed} | {rate:.0f} | By the gateway (`X-Tomato-Overhead-Ms`) | {overhead} |"
            )
            print(f"| | | | By the client: first token minus the mock's 200 ms | {added} |")
            await asyncio.sleep(4)  # let the gateway finish storing answers


if __name__ == "__main__":
    gc.disable()  # pauses in this script would look like gateway latency
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost"))
