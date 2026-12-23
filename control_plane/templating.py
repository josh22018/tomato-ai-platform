from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.templating import Jinja2Templates

IST = timezone(timedelta(hours=5, minutes=30))

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def format_time(value: datetime) -> str:
    return value.astimezone(IST).strftime("%d %b, %H:%M:%S")


def format_ms(value: float | None) -> str:
    if value is None:
        return "–"
    return f"{value / 1000:.2f} s" if value >= 1000 else f"{value:.0f} ms"


def format_rupees(value) -> str:
    """Single requests cost tiny amounts, so small values keep more digits."""
    value = float(value or 0)
    return f"₹{value:,.2f}" if value >= 1 or value == 0 else f"₹{value:.4f}"


def format_percent(value: float | None) -> str:
    return "–" if value is None else f"{value * 100:.1f}%"


templates.env.filters.update(time=format_time, ms=format_ms, rupees=format_rupees, percent=format_percent)
