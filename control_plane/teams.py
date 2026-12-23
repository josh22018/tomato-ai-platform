"""Team pages: limits, budgets, API keys and routing policies. The gateway sees a change within 10 s."""

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from control_plane.login import require_admin
from control_plane.templating import templates
from shared.config import settings
from shared.database import open_session
from shared.pricing import MODELS
from shared.tables import ApiKey, Route, Team
from shared.teams import create_team_with_key, generate_api_key, hash_api_key

router = APIRouter(dependencies=[Depends(require_admin)])

STRATEGIES = ["cheapest", "fastest", "best_quality"]

# Budgets reset on the first of the month in India.
SPEND_THIS_MONTH_SQL = text("""
    SELECT team_id, sum(cost_inr) AS cost_inr, sum(input_tokens + output_tokens) AS tokens
    FROM traces
    WHERE created_at >= date_trunc('month', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata'
    GROUP BY team_id
""")


@router.get("/admin/teams")
async def list_teams(request: Request, show_eval: bool = False):
    query = select(Team).order_by(Team.is_eval, Team.name).limit(200)
    if not show_eval:
        query = query.where(Team.is_eval.is_(False))
    async with open_session() as session:
        teams = (await session.scalars(query)).all()
        spend = {row.team_id: row for row in await session.execute(SPEND_THIS_MONTH_SQL)}
    context = {"teams": teams, "spend": spend, "show_eval": show_eval}
    return templates.TemplateResponse(request, "teams.html", context)


@router.post("/admin/teams")
async def create_team(
    request: Request,
    name: str = Form(min_length=1, max_length=60),
    rpm_limit: int = Form(ge=0),
    budget_inr: Decimal = Form(ge=0, le=10_000_000),
):
    async with open_session() as session:
        if await session.scalar(select(Team.id).where(Team.name == name)):
            raise HTTPException(400, f"A team named {name} already exists.")
        api_key = await create_team_with_key(session, name, rpm_limit, budget_inr, blocked_topics=[])
        team_id = await session.scalar(select(Team.id).where(Team.name == name))
    return show_new_key(request, team_id, api_key)


@router.get("/admin/teams/{team_id}")
async def team_page(request: Request, team_id: int):
    async with open_session() as session:
        team = await find_team(session, team_id)
        keys = (
            await session.scalars(select(ApiKey).where(ApiKey.team_id == team_id).order_by(ApiKey.id))
        ).all()
        routes = (
            await session.scalars(select(Route).where(Route.team_id == team_id).order_by(Route.id))
        ).all()
        spend = {row.team_id: row for row in await session.execute(SPEND_THIS_MONTH_SQL)}
    context = {
        "team": team,
        "keys": keys,
        "routes": routes,
        "spend": spend.get(team_id),
        "strategies": STRATEGIES,
        "models": available_models(),
    }
    return templates.TemplateResponse(request, "team.html", context)


@router.post("/admin/teams/{team_id}")
async def update_team(
    team_id: int,
    rpm_limit: int = Form(ge=0),
    budget_inr: Decimal = Form(ge=0, le=10_000_000),
    budget_tokens: int = Form(ge=0),
    blocked_topics: str = Form(default=""),
    cache_enabled: bool = Form(default=False),  # a browser does not send an unticked checkbox
    cache_threshold: float = Form(ge=0.5, le=1),
    cache_ttl_seconds: int = Form(ge=1, le=30 * 24 * 3600),
    cache_max_temperature: float = Form(ge=0, le=2),
):
    async with open_session() as session:
        team = await find_team(session, team_id)
        team.rpm_limit = rpm_limit
        team.budget_inr = budget_inr
        team.budget_tokens = budget_tokens
        team.blocked_topics = [topic.strip() for topic in blocked_topics.split(",") if topic.strip()]
        team.cache_enabled = cache_enabled
        team.cache_threshold = cache_threshold
        team.cache_ttl_seconds = cache_ttl_seconds
        team.cache_max_temperature = cache_max_temperature
        await session.commit()
    return back_to_team(team_id)


@router.post("/admin/teams/{team_id}/keys")
async def create_key(request: Request, team_id: int):
    api_key = generate_api_key()
    async with open_session() as session:
        await find_team(session, team_id)
        session.add(ApiKey(team_id=team_id, key_hash=hash_api_key(api_key), key_prefix=api_key[:10]))
        await session.commit()
    return show_new_key(request, team_id, api_key)


@router.post("/admin/teams/{team_id}/keys/{key_id}/revoke")
async def revoke_key(team_id: int, key_id: int):
    async with open_session() as session:
        key = await session.get(ApiKey, key_id)
        if key is None or key.team_id != team_id:
            raise HTTPException(404, "There is no such key.")
        key.revoked_at = key.revoked_at or datetime.now(UTC)
        await session.commit()
    return back_to_team(team_id)


@router.post("/admin/teams/{team_id}/routes")
async def save_route(
    team_id: int,
    name: str = Form(pattern=r"^[a-z0-9-]{1,40}$"),
    strategy: str = Form(),
    models: list[str] = Form(default=[]),
    shadow_model: str = Form(default=""),
    shadow_percent: int = Form(default=0, ge=0, le=100),
):
    """Creates the route, or replaces the one with the same name."""
    check_policy(name, strategy, models)
    if shadow_model and shadow_model not in available_models():
        raise HTTPException(400, "Unknown shadow model.")
    async with open_session() as session:
        await find_team(session, team_id)
        route = await session.scalar(select(Route).where(Route.team_id == team_id, Route.name == name))
        if route is None:
            route = Route(team_id=team_id, name=name)
            session.add(route)
        route.strategy = strategy
        route.models = models
        route.shadow_model = shadow_model or None
        route.shadow_percent = shadow_percent
        await session.commit()
    return back_to_team(team_id)


@router.post("/admin/teams/{team_id}/routes/{name}/delete")
async def delete_route(team_id: int, name: str):
    if name == "default":
        raise HTTPException(400, "The default route cannot be deleted: unknown model names use it.")
    async with open_session() as session:
        route = await session.scalar(select(Route).where(Route.team_id == team_id, Route.name == name))
        if route is None:
            raise HTTPException(404, "There is no such route.")
        await session.delete(route)
        await session.commit()
    return back_to_team(team_id)


def check_policy(name: str, strategy: str, models: list[str]) -> None:
    if strategy not in STRATEGIES:
        raise HTTPException(400, "Unknown strategy.")
    if name in MODELS:
        raise HTTPException(400, "A route cannot have the name of a model.")
    if not set(models) <= set(available_models()):
        raise HTTPException(400, "Unknown model.")
    if len({MODELS[model].provider for model in models}) < 2:
        raise HTTPException(400, "Choose models from at least two providers, so that fallback is possible.")


def available_models() -> list[str]:
    return [name for name, info in MODELS.items() if info.provider in settings.provider_names()]


async def find_team(session: AsyncSession, team_id: int) -> Team:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(404, "There is no such team.")
    return team


def show_new_key(request: Request, team_id: int, api_key: str):
    """The only time the key is visible. It is not put in a redirect, because URLs and cookies are stored."""
    context = {"team_id": team_id, "api_key": api_key}
    headers = {"Cache-Control": "no-store"}
    return templates.TemplateResponse(request, "new_key.html", context, headers=headers)


def back_to_team(team_id: int) -> RedirectResponse:
    return RedirectResponse(f"/admin/teams/{team_id}", status_code=303)
