"""The model catalogue: which provider serves each model, its price and its quality rank.

Prices were read from the provider docs on 23 Dec 2026.
gemini-3.8-flash doubles to 1.50 / 7.50 on 1 Jan 2027.
"""

from dataclasses import dataclass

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
    "gemini-2.5-flash-lite": ModelInfo("gemini", 0.10, 0.40, quality_rank=3),
    "openai/gpt-oss-20b": ModelInfo("groq", 0.17, 0.36, quality_rank=4),
    "mock-model": ModelInfo("mock", 0.0, 0.0, quality_rank=99),
}

DEFAULT_ROUTE_MODELS = [name for name, info in MODELS.items() if info.provider != "mock"]


def cost_inr(model: str, input_tokens: int, output_tokens: int) -> float:
    info = MODELS[model]
    usd = (
        input_tokens * info.input_usd_per_million + output_tokens * info.output_usd_per_million
    ) / 1_000_000
    return usd * settings.usd_to_inr
