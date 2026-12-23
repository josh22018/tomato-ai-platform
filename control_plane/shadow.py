"""The shadow traffic report: live model against candidate, on the same real requests."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select, text

from control_plane.login import require_admin
from control_plane.templating import templates
from shared.database import open_session
from shared.tables import ShadowResult, Team

router = APIRouter(dependencies=[Depends(require_admin)])

# Failed candidate calls are counted separately and left out of the comparison.
REPORT_SQL = text("""
    SELECT teams.name AS team, route, live_model, shadow_model,
           count(*) AS requests,
           count(*) FILTER (WHERE shadow_error <> '') AS errors,
           avg((lower(trim(live_answer)) = lower(trim(shadow_answer)))::int)
               FILTER (WHERE shadow_error = '') AS same_answer,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY live_latency_ms)
               FILTER (WHERE shadow_error = '') AS live_p50,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY shadow_latency_ms)
               FILTER (WHERE shadow_error = '') AS shadow_p50,
           sum(live_cost_inr) FILTER (WHERE shadow_error = '') AS live_cost,
           sum(shadow_cost_inr) FILTER (WHERE shadow_error = '') AS shadow_cost
    FROM shadow_results JOIN teams ON teams.id = shadow_results.team_id
    GROUP BY teams.name, route, live_model, shadow_model ORDER BY requests DESC LIMIT 50
""")


@router.get("/admin/shadow")
async def report(request: Request):
    recent_query = (
        select(ShadowResult, Team.name)
        .join(Team, Team.id == ShadowResult.team_id)
        .order_by(ShadowResult.created_at.desc())
        .limit(20)
    )
    async with open_session() as session:
        rows = (await session.execute(REPORT_SQL)).all()
        recent = (await session.execute(recent_query)).all()
    return templates.TemplateResponse(request, "shadow.html", {"rows": rows, "recent": recent})
