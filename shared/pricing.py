"""The model catalogue: which provider serves each model, its price and its quality rank.

Prices were read from the provider docs on 25 Dec 2026.
"""

from dataclasses import dataclass
from datetime import date

from shared.config import settings


@dataclass(frozen=True)
class ModelInfo:
    provider: str
    input_usd_per_million: float
    output_usd_per_million: float
    quality_rank: int  # 1 is best


MODELS = {
    "gemini-3.8-flash": ModelInfo("gemini", 0.75, 3.75, quality_rank=1),
    "openai/gpt-oss-120b": ModelInfo("groq", 0.33, 0.71, quality_rank=2),
    "gemini-3.5-flash-lite": ModelInfo("gemini", 0.30, 2.50, quality_rank=3),
    # Google lets only accounts that used Gemini 2.5 before call this one. If ours cannot, we skip it.
    "gemini-2.5-flash-lite": ModelInfo("gemini", 0.10, 0.40, quality_rank=4),
    "openai/gpt-oss-20b": ModelInfo("groq", 0.17, 0.36, quality_rank=5),
    "mock-model": ModelInfo("mock", 0.0, 0.0, quality_rank=99),
}

# Announced price changes: model -> (first day, new input price, new output price)
PRICE_CHANGES = {"gemini-3.8-flash": (date(2027, 1, 1), 1.50, 7.50)}

DEFAULT_ROUTE_MODELS = [name for name, info in MODELS.items() if info.provider != "mock"]


def usd_prices(model: str, day: date) -> tuple[float, float]:
    """(input, output) price per million tokens on this day."""
    if model in PRICE_CHANGES:
        first_day, input_usd, output_usd = PRICE_CHANGES[model]
        if day >= first_day:
            return input_usd, output_usd
    return MODELS[model].input_usd_per_million, MODELS[model].output_usd_per_million


def cost_inr(model: str, input_tokens: int, output_tokens: int) -> float:
    input_usd, output_usd = usd_prices(model, date.today())
    usd = (input_tokens * input_usd + output_tokens * output_usd) / 1_000_000
    return usd * settings.usd_to_inr
