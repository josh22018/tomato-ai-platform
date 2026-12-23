"""Reads prompts from the registry. The control plane writes them."""

import re
import time

from sqlalchemy import func, select

from shared.database import open_session
from shared.errors import ApiError
from shared.tables import Prompt, PromptVersion

CACHE_SECONDS = 10  # a promoted version is live within this time
PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")


class PromptStore:
    def __init__(self):
        self.cache: dict[tuple[str, int | None], tuple[float, PromptVersion]] = {}

    async def get(self, name: str, version: int | None) -> PromptVersion:
        """The given version, or the active one if the version is None."""
        expires_at, prompt_version = self.cache.get((name, version), (0.0, None))
        if time.monotonic() > expires_at:
            prompt_version = await load_version(name, version)
            if prompt_version is None:
                raise bad_prompt(f"Prompt '{name}' or its version does not exist.")
            self.cache[(name, version)] = (time.monotonic() + CACHE_SECONDS, prompt_version)
        return prompt_version


async def load_version(name: str, version: int | None) -> PromptVersion | None:
    query = (
        select(PromptVersion)
        .join(Prompt, Prompt.id == PromptVersion.prompt_id)
        .where(Prompt.name == name, PromptVersion.version == func.coalesce(version, Prompt.active_version))
    )
    async with open_session() as session:
        return await session.scalar(query)


def render_prompt(template: str, variables: dict) -> str:
    """Replaces each {{name}}. One pass, so a value that contains {{...}} is left as it is."""
    missing = sorted(set(PLACEHOLDER.findall(template)) - set(variables))
    if missing:
        raise bad_prompt(f"Missing prompt variables: {', '.join(missing)}")
    return PLACEHOLDER.sub(lambda match: str(variables[match.group(1)]), template)


def bad_prompt(message: str) -> ApiError:
    return ApiError(400, message, "invalid_request_error", "invalid_prompt")
