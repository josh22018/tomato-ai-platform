"""An MCP server, so that an AI assistant can answer "which team spent the most yesterday?".

It has two tools. Both only read the traces table. Every request needs MCP_API_KEY.
"""

import secrets
from datetime import UTC, date, datetime, time, timedelta, timezone

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import text
from starlette.responses import JSONResponse

from shared.config import settings
from shared.database import open_session
from shared.redactor import configure_logging

IST = timezone(timedelta(hours=5, minutes=30))

SPENDING_SQL = text("""
    SELECT teams.name AS team, round(sum(cost_inr), 4)::float AS cost_inr, count(*) AS requests,
           sum(input_tokens + output_tokens) AS tokens
    FROM traces JOIN teams ON teams.id = traces.team_id
    WHERE traces.created_at >= :start AND traces.created_at < :end
    GROUP BY teams.id ORDER BY cost_inr DESC, requests DESC LIMIT 20
""")

# The same definitions as on the dashboard: latency counts only successful requests.
HEALTH_SQL = text("""
    SELECT count(*) AS requests,
           count(*) FILTER (WHERE status_code >= 500) AS failed,
           count(*) FILTER (WHERE status_code BETWEEN 400 AND 498) AS refused,
           count(*) FILTER (WHERE jsonb_array_length(attempts) > 1 AND status_code = 200)
               AS saved_by_retry_or_fallback,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status_code = 200) AS p50_ms,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status_code = 200) AS p95_ms
    FROM traces WHERE created_at >= :start
""")

server = MCPServer("tomato-ai-platform", instructions="Spending and health of Tomato's LLM platform.")


@server.tool()
async def team_spending(day: str = "yesterday") -> dict:
    """What each team spent on LLM calls on one day, highest first. At most 20 teams.

    day: "today", "yesterday" or a date like 2026-12-25. Days are in Indian time. Traces are kept for 35 days.
    """
    chosen = parse_day(day, today=datetime.now(IST).date())
    start = datetime.combine(chosen, time(), IST)
    async with open_session() as session:
        rows = await session.execute(SPENDING_SQL, {"start": start, "end": start + timedelta(days=1)})
        return {"day": chosen.isoformat(), "teams": [dict(row) for row in rows.mappings()]}


@server.tool()
async def platform_health(hours: int = 24) -> dict:
    """Number of requests, failures and latency in the last hours (1 to 720)."""
    hours = min(max(hours, 1), 720)
    async with open_session() as session:
        rows = await session.execute(HEALTH_SQL, {"start": datetime.now(UTC) - timedelta(hours=hours)})
        return {"hours": hours, **rows.mappings().one()}


def parse_day(day: str, today: date) -> date:
    if day == "today":
        return today
    if day == "yesterday":
        return today - timedelta(days=1)
    try:
        return date.fromisoformat(day)
    except ValueError as error:  # a ToolError's text is sent to the assistant, so that it can correct itself
        raise ToolError('day must be "today", "yesterday" or a date like 2026-12-25.') from error


class RequireKey:
    """Refuses every HTTP request without the right key."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            sent = dict(scope["headers"]).get(b"authorization", b"")
            expected = f"Bearer {settings.mcp_api_key}".encode()
            if not settings.mcp_api_key or not secrets.compare_digest(sent, expected):
                error = {
                    "message": "Invalid MCP key.",
                    "type": "authentication_error",
                    "code": "invalid_api_key",
                }
                await JSONResponse({"error": error}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


configure_logging()
app = RequireKey(
    server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # This check protects servers without a login on a developer's laptop. Ours needs a key.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
)
