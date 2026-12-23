"""The dashboard and the page for one trace. All numbers come from the traces table."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, text

from control_plane.chart import LatencyBucket, build_chart
from control_plane.login import require_admin
from control_plane.templating import IST, templates
from shared.database import open_session
from shared.tables import Team, Trace

router = APIRouter(dependencies=[Depends(require_admin)])

# window in hours -> (name, minutes per point in the chart)
WINDOWS = {1: ("Last hour", 5), 24: ("Last 24 hours", 60), 168: ("Last 7 days", 360)}

# Latency counts only successful requests: a refused request is fast and would hide a slow provider.
TOTALS_SQL = text("""
    SELECT count(*) AS requests,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status_code = 200) AS p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status_code = 200) AS p95,
           count(*) FILTER (WHERE status_code >= 500)::float / nullif(count(*), 0) AS error_rate,
           count(*) FILTER (WHERE status_code BETWEEN 400 AND 498) AS refused,
           count(*) FILTER (WHERE cache_status = 'hit')::float
               / nullif(count(*) FILTER (WHERE cache_status IN ('hit', 'miss')), 0) AS cache_hit_rate,
           count(*) FILTER (WHERE jsonb_array_length(attempts) > 1 AND status_code = 200) AS rescued,
           coalesce(sum(cost_inr), 0) AS cost_inr
    FROM traces WHERE created_at >= :since
""")

LATENCY_SQL = text("""
    SELECT date_bin(make_interval(mins => :minutes), created_at, :since) AS bucket,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95
    FROM traces WHERE created_at >= :since AND status_code = 200
    GROUP BY bucket
""")

TEAMS_SQL = text("""
    SELECT teams.name, count(*) AS requests, sum(cost_inr) AS cost_inr,
           sum(input_tokens + output_tokens) AS tokens
    FROM traces JOIN teams ON teams.id = traces.team_id
    WHERE traces.created_at >= :since
    GROUP BY teams.id ORDER BY cost_inr DESC, requests DESC LIMIT 10
""")

MODELS_SQL = text("""
    SELECT provider, model, count(*) AS requests,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
           sum(cost_inr) AS cost_inr
    FROM traces WHERE created_at >= :since AND model <> '' AND cache_status <> 'hit'
    GROUP BY provider, model ORDER BY requests DESC
""")


@router.get("/admin")
async def dashboard(request: Request, hours: int = 24):
    if hours not in WINDOWS:
        hours = 24
    name, minutes = WINDOWS[hours]
    # Start on a whole bucket, so that the points do not move on every refresh.
    now = datetime.now(UTC)
    bucket = timedelta(minutes=minutes)
    epoch = datetime(2026, 1, 1, tzinfo=IST)
    since = now - (now - epoch) % bucket - timedelta(hours=hours) + bucket

    async with open_session() as session:
        totals = (await session.execute(TOTALS_SQL, {"since": since})).one()
        latency = (await session.execute(LATENCY_SQL, {"since": since, "minutes": minutes})).all()
        teams = (await session.execute(TEAMS_SQL, {"since": since})).all()
        models = (await session.execute(MODELS_SQL, {"since": since})).all()
        recent = (
            await session.execute(
                select(Trace, Team.name)
                .join(Team, Team.id == Trace.team_id)
                .order_by(Trace.created_at.desc())
                .limit(25)
            )
        ).all()

    by_bucket = {row.bucket: row for row in latency}
    label_format = "%d %b %H:%M" if hours > 24 else "%H:%M"
    points = []
    for index in range(hours * 60 // minutes):
        start = since + index * bucket
        row = by_bucket.get(start)
        label = start.astimezone(IST).strftime(label_format)
        points.append(LatencyBucket(label, row and row.p50, row and row.p95))

    context = {
        "hours": hours,
        "window_name": name,
        "windows": WINDOWS,
        "totals": totals,
        "chart": build_chart(points),
        "teams": teams,
        "highest_cost": max([float(team.cost_inr) for team in teams], default=0),
        "models": models,
        "recent": recent,
    }
    return templates.TemplateResponse(request, "dashboard.html", context)


@router.get("/admin/traces/{request_id}")
async def trace_page(request: Request, request_id: str):
    query = (
        select(Trace, Team.name).join(Team, Team.id == Trace.team_id).where(Trace.request_id == request_id)
    )
    async with open_session() as session:
        row = (await session.execute(query)).first()
    if row is None:
        raise HTTPException(404, "There is no such trace. New traces take a few seconds to arrive.")
    trace, team_name = row
    return templates.TemplateResponse(request, "trace.html", {"trace": trace, "team_name": team_name})
