"""Eval pages: start a run and compare the results. The worker does the actual work."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, text

from control_plane.login import require_admin
from control_plane.templating import templates
from shared.config import settings
from shared.database import open_session
from shared.pricing import MODELS
from shared.tables import EvalCase, EvalDataset, EvalResult, EvalRun, Prompt, PromptVersion

router = APIRouter(dependencies=[Depends(require_admin)])

# Failed calls count as wrong answers, but not towards latency.
SUMMARY_SQL = text("""
    SELECT version, model,
           avg(passed::int) AS accuracy,
           count(*) AS answers,
           count(*) FILTER (WHERE error <> '') AS errors,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE error = '') AS p50,
           sum(cost_inr) AS cost_inr
    FROM eval_results WHERE run_id = :run_id
    GROUP BY version, model ORDER BY accuracy DESC, cost_inr
""")


@router.get("/admin/evals")
async def list_evals(request: Request):
    runs_query = (
        select(EvalRun, EvalDataset.name.label("dataset"), Prompt.name.label("prompt"))
        .join(EvalDataset, EvalDataset.id == EvalRun.dataset_id)
        .join(Prompt, Prompt.id == EvalRun.prompt_id)
        .order_by(EvalRun.id.desc())
        .limit(50)
    )
    datasets_query = (
        select(EvalDataset, func.count(EvalCase.id))
        .join(EvalCase, EvalCase.dataset_id == EvalDataset.id)
        .group_by(EvalDataset.id)
        .order_by(EvalDataset.id.desc())  # the newest is preselected
    )
    async with open_session() as session:
        runs = (await session.execute(runs_query)).all()
        datasets = (await session.execute(datasets_query)).all()
        prompts = (await session.scalars(select(Prompt).order_by(Prompt.name.desc()))).all()
    models = [name for name, info in MODELS.items() if info.provider in settings.provider_names()]
    context = {"runs": runs, "datasets": datasets, "prompts": prompts, "models": models}
    return templates.TemplateResponse(request, "evals.html", context)


@router.post("/admin/evals")
async def start_run(
    dataset_id: int = Form(),
    prompt_id: int = Form(),
    version_a: int = Form(),
    version_b: int = Form(),
    model_a: str = Form(),
    model_b: str = Form(),
):
    versions, models = sorted({version_a, version_b}), sorted({model_a, model_b})
    if not set(models) <= set(MODELS):
        raise HTTPException(400, "Unknown model.")
    async with open_session() as session:
        found = await session.scalar(
            select(func.count()).where(
                PromptVersion.prompt_id == prompt_id, PromptVersion.version.in_(versions)
            )
        )
        if found != len(versions) or await session.get(EvalDataset, dataset_id) is None:
            raise HTTPException(400, "The prompt does not have that version, or the dataset is missing.")
        # The worker looks for queued runs every two seconds.
        run = EvalRun(
            dataset_id=dataset_id, prompt_id=prompt_id, versions=versions, models=models, status="queued"
        )
        session.add(run)
        await session.commit()
    return RedirectResponse(f"/admin/evals/{run.id}", status_code=303)


@router.get("/admin/evals/{run_id}")
async def run_page(request: Request, run_id: int):
    async with open_session() as session:
        run = await session.get(EvalRun, run_id)
        if run is None:
            raise HTTPException(404, "There is no such run.")
        prompt = await session.get(Prompt, run.prompt_id)
        cases_query = select(EvalCase).where(EvalCase.dataset_id == run.dataset_id).order_by(EvalCase.id)
        cases = (await session.scalars(cases_query)).all()
        results = (await session.scalars(select(EvalResult).where(EvalResult.run_id == run_id))).all()
        summary = (await session.execute(SUMMARY_SQL, {"run_id": run_id})).all()
    context = {
        "run": run,
        "prompt": prompt,
        "cases": cases,
        "summary": summary,
        "done": len(results),
        "total": len(cases) * len(run.versions) * len(run.models),
        "columns": [(version, model) for version in run.versions for model in run.models],
        "results": {(result.case_id, result.version, result.model): result for result in results},
    }
    return templates.TemplateResponse(request, "eval_run.html", context)
