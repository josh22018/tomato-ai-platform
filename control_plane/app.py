"""Control plane. Phase 1 has only the evaluation hooks; the admin UI comes later."""

import secrets
from decimal import Decimal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from shared.config import settings
from shared.database import open_session
from shared.errors import ApiError, install_error_handlers
from shared.redactor import configure_logging
from shared.teams import create_team_with_key

# The eval endpoint is public and spends real money, so its defaults are small.
EVAL_DEFAULT_RPM = 60
EVAL_DEFAULT_BUDGET_INR = Decimal("20")

configure_logging()
app = FastAPI(title="Tomato control plane")
install_error_handlers(app)


class EvalTeamRequest(BaseModel):
    rpm: int | None = Field(default=None, ge=0)
    budget_inr: Decimal | None = Field(default=None, ge=0, le=1_000_000)
    blocked_topics: list[str] | None = None


def require_eval_hooks() -> None:
    if not settings.eval_hooks_enabled:
        raise ApiError(404, "Not found", "invalid_request_error", "not_found")


@app.post("/api/eval/team", dependencies=[Depends(require_eval_hooks)])
async def create_eval_team(body: EvalTeamRequest | None = None) -> dict:
    body = body or EvalTeamRequest()
    async with open_session() as session:
        api_key = await create_team_with_key(
            session,
            name=f"eval-{secrets.token_hex(4)}",
            rpm_limit=EVAL_DEFAULT_RPM if body.rpm is None else body.rpm,
            budget_inr=EVAL_DEFAULT_BUDGET_INR if body.budget_inr is None else body.budget_inr,
            blocked_topics=body.blocked_topics or [],
            is_eval=True,
        )
    return {"api_key": api_key}


@app.get("/api/eval/providers", dependencies=[Depends(require_eval_hooks)])
async def list_eval_providers() -> dict:
    return {"providers": settings.provider_names()}


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}
