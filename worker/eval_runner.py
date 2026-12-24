"""Runs evals: every case x every prompt version x every model, through the gateway."""

import asyncio
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from shared.database import open_session
from shared.tables import EvalCase, EvalResult, EvalRun, Prompt
from worker.gateway_client import Answer, ask_gateway

logger = logging.getLogger("worker.evals")


async def run_evals() -> None:
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            try:
                run = await next_run()
                if run:
                    await execute_run(run, client)
                else:
                    await asyncio.sleep(2)
            except* (SQLAlchemyError, OSError) as errors:  # except*: a TaskGroup raises errors as a group
                logger.warning("will retry in 2 s: %s", type(errors.exceptions[0]).__name__)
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
        cases = (
            await session.scalars(
                select(EvalCase).where(EvalCase.dataset_id == run.dataset_id).order_by(EvalCase.id)
            )
        ).all()
        results = (await session.scalars(select(EvalResult).where(EvalResult.run_id == run.id))).all()
    finished = {(result.case_id, result.version, result.model) for result in results}

    async def run_model(model: str) -> None:
        # One call at a time per model, to stay within small provider rate limits.
        for version in run.versions:
            for case in cases:
                if (case.id, version, model) not in finished:
                    body = {
                        "model": model,
                        "temperature": 0,
                        "prompt": {"id": prompt.name, "version": version, "variables": case.variables},
                        "messages": [{"role": "user", "content": case.user_message}],
                    }
                    answer = await ask_gateway(client, body)
                    await save_result(run.id, case, version, model, answer)

    # If one model's task fails, a TaskGroup stops the other too. With gather it would continue in the
    # background while the run starts again, and make the same calls twice.
    async with asyncio.TaskGroup() as tasks:
        for model in run.models:
            tasks.create_task(run_model(model))
    await set_status(run.id, "done")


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
                output=answer.text,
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
