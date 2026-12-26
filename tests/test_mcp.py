from datetime import date

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server.app import parse_day


def test_days():
    today = date(2027, 1, 1)
    assert parse_day("today", today) == today
    assert parse_day("yesterday", today) == date(2026, 12, 31)
    assert parse_day("2026-12-25", today) == date(2026, 12, 25)
    with pytest.raises(ToolError, match="yesterday"):
        parse_day("last tuesday", today)
