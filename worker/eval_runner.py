"""Runs evals: every case x every prompt version x every model, through the gateway."""

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from shared.config import settings
from shared.database import open_session
from shared.tables import EvalCase, EvalResult, EvalRun, Prompt

logger = logging.getLogger("worker.evals")

MAX_TRIES = 6
MAX_WAIT_SECONDS = 60


@dataclass
class Answer:
    text: str = ""
    error: str = ""
    latency_ms: float = 0.0
    cost_inr: float = 0.0


async def run_evals() -> None:
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            try:
                run = await next_run()
                if run:
                    await execute_run(run, client)
                else:
                    await asyncio.sleep(2)
            except (SQLAlchemyError, OSError) as error:
                logger.warning("will retry in 2 s: %s", type(error).__name__)
                await asyncio.sleep(2)


async def next_run() -> EvalRun | None:
    """The oldest unfinished run. "running" is included: it means that the worker restarted in the middle."""
    query = select(EvalRun).where(EvalRun.status.in_(["queued", "running"])).order_by(EvalRun.id).limit(1)
    async with open_session() as session:
        return await session.scalar(query)


async def execute_run(run: EvalRun, client: httpx.AsyncClient) -> None:
    await set_status(run.id, "running")
    async with open_session() as session:
        prompt = await session.get(Prompt, run.prompt_id)
        cases = (await session.scalars(select(EvalCase).where(EvalCase.dataset_id == run.dataset_id))).all()
        results = (await session.scalars(select(EvalResult).where(EvalResult.run_id == run.id))).all()
    finished = {(result.case_id, result.version, result.model) for result in results}

    async def run_model(model: str) -> None:
        # One call at a time per model, to stay within small provider rate limits.
        for version in run.versions:
            for case in cases:
                if (case.id, version, model) not in finished:
                    answer = await ask_gateway(client, prompt.name, version, model, case)
                    await save_result(run.id, case, version, model, answer)

    await asyncio.gather(*[run_model(model) for model in run.models])
    await set_status(run.id, "done")


async def ask_gateway(
    client: httpx.AsyncClient, prompt_name: str, version: int, model: str, case: EvalCase
) -> Answer:
    body = {
        "model": model,
        "temperature": 0,
        "prompt": {"id": prompt_name, "version": version, "variables": case.variables},
        "messages": [{"role": "user", "content": case.user_message}],
    }
    headers = {
        "Authorization": f"Bearer {settings.eval_runner_api_key}",
        "X-Tomato-No-Fallback": "true",  # we must measure exactly this model
        "X-Tomato-Cache": "bypass",
    }
    answer = Answer(error="no answer")
    for _ in range(MAX_TRIES):
        started = time.monotonic()
        try:
            response = await client.post(
                f"{settings.gateway_url}/chat/completions", json=body, headers=headers
            )
        except httpx.HTTPError as error:
            answer = Answer(error=type(error).__name__)
            await asyncio.sleep(5)
            continue

        latency_ms = (time.monotonic() - started) * 1000
        if response.status_code == 200:
            text = response.json()["choices"][0]["message"].get("content") or ""
            return Answer(text, "", latency_ms, float(response.headers["x-tomato-cost-inr"]))

        answer = Answer(error=response.json()["error"]["code"], latency_ms=latency_ms)
        is_temporary = response.status_code in (429, 503) and answer.error != "budget_exceeded"
        if not is_temporary:
            return answer
        # A rate limit says nothing about the model's quality, so wait instead of counting a wrong answer.
        await asyncio.sleep(min(float(response.headers.get("retry-after", 5)), MAX_WAIT_SECONDS))
    return answer


def is_correct(check_type: str, output: str, expected: str) -> bool:
    output, expected = output.strip().strip(".").casefold(), expected.casefold()
    return expected in output if check_type == "contains" else output == expected


async def save_result(run_id: int, case: EvalCase, version: int, model: str, answer: Answer) -> None:
    async with open_session() as session:
        session.add(
            EvalResult(
                run_id=run_id,
                case_id=case.id,
                version=version,
                model=model,
                passed=not answer.error and is_correct(case.check_type, answer.text, case.expected),
                output=answer.text.replace("\0", ""),
                error=answer.error,
                latency_ms=answer.latency_ms,
                cost_inr=answer.cost_inr,
            )
        )
        await session.commit()


async def set_status(run_id: int, status: str) -> None:
    async with open_session() as session:
        run = await session.get(EvalRun, run_id)
        run.status = status
        await session.commit()
