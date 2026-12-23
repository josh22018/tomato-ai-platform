"""Semantic cache: reuse an answer when the same team asks the same thing in slightly different words.

A wrong answer is worse than a miss, so a hit needs three things:
1. the same scope: team, route, settings and all earlier messages (scope_hash)
2. the same meaningful words in the same order
3. embedding similarity of at least the team's threshold

Similarity alone is not enough: "flights from Delhi to Mumbai" and "flights from Mumbai to Delhi"
score 0.996. Run scripts/measure_cache.py to see the numbers.
"""

import asyncio
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastembed import TextEmbedding
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from shared.database import open_session
from shared.pricing import MODELS
from shared.tables import CacheEntry

logger = logging.getLogger("gateway.cache")

EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"  # the Dockerfile downloads the same model
MAX_QUESTION_CHARACTERS = 500  # embedding time grows with length: 6 ms for a short question

# Words that may differ between two questions with the same answer.
FILLER_WORDS = {
    *("a", "an", "the", "is", "are", "do", "does", "can", "could", "would", "you", "me"),
    *("what", "what's", "whats", "tell", "explain", "please", "kindly", "hi", "hello", "hey"),
}


@dataclass(frozen=True)
class CacheKey:
    team_id: int
    scope_hash: str
    question: str


@dataclass(frozen=True)
class CachedAnswer:
    text: str
    model: str


def build_cache_key(team_id: int, target: str, payload: dict, max_temperature: float) -> CacheKey | None:
    """Returns None if this request must not use the cache. `target` is the route or the pinned model."""
    *earlier_messages, last_message = payload["messages"]
    question = last_message.get("content")
    if payload.get("tools") or (payload.get("temperature") or 0) > max_temperature:
        return None
    if last_message["role"] != "user" or not isinstance(question, str):
        return None
    if not question.strip() or len(question) > MAX_QUESTION_CHARACTERS:
        return None

    # Every setting is included, so a new one can never be forgotten.
    settings = {name: value for name, value in payload.items() if name != "messages"}
    scope = json.dumps([team_id, target, settings, earlier_messages], sort_keys=True)
    return CacheKey(team_id, hashlib.sha256(scope.encode()).hexdigest(), question)


def meaningful_words(question: str) -> str:
    """The question without punctuation, capitals and filler words. Equal results mean equal questions."""
    words = [word.strip(".,!?;:\"'()") for word in question.casefold().replace("’", "'").split()]
    return " ".join(word for word in words if word and word not in FILLER_WORDS)


class SemanticCache:
    def __init__(self):
        self.model = TextEmbedding(EMBEDDING_MODEL, threads=1)
        # One thread: embedding is CPU work, so more threads would only compete with the event loop.
        self.executor = ThreadPoolExecutor(max_workers=1)

    async def embed(self, text: str) -> list[float]:
        def run() -> list[float]:
            return next(iter(self.model.embed([text]))).tolist()

        return await asyncio.get_running_loop().run_in_executor(self.executor, run)

    async def find(self, key: CacheKey, threshold: float) -> CachedAnswer | None:
        possible_hits = (
            select(CacheEntry)
            .where(
                CacheEntry.team_id == key.team_id,
                CacheEntry.scope_hash == key.scope_hash,
                CacheEntry.meaningful_words == meaningful_words(key.question),
                CacheEntry.model.in_(MODELS),
                CacheEntry.expires_at > datetime.now(UTC),
            )
            .order_by((CacheEntry.question == key.question).desc())  # the identical question first
            .limit(1)
        )
        try:
            async with open_session() as session:
                entry = await session.scalar(possible_hits)
            # Most questions stop here, which saves the slow part: the embedding.
            if entry is None:
                return None
            if entry.question == key.question:  # identical text, so the similarity is 1
                return CachedAnswer(entry.answer, entry.model)

            distance = CacheEntry.embedding.cosine_distance(await self.embed(key.question))
            closest = possible_hits.where(distance <= 1 - threshold).order_by(None).order_by(distance)
            async with open_session() as session:
                entry = await session.scalar(closest)
        except (SQLAlchemyError, OSError) as error:
            logger.warning("cache lookup failed, continuing without it: %s", type(error).__name__)
            return None
        return CachedAnswer(entry.answer, entry.model) if entry else None

    async def store(self, key: CacheKey, answer: CachedAnswer, ttl_seconds: int) -> None:
        now = datetime.now(UTC)
        entry = CacheEntry(
            team_id=key.team_id,
            scope_hash=key.scope_hash,
            question=key.question,
            meaningful_words=meaningful_words(key.question),
            embedding=await self.embed(key.question),
            answer=answer.text,
            model=answer.model,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        expired = delete(CacheEntry).where(CacheEntry.team_id == key.team_id, CacheEntry.expires_at <= now)
        try:
            async with open_session() as session:
                await session.execute(expired)
                session.add(entry)
                await session.commit()
        except (SQLAlchemyError, OSError) as error:
            logger.warning("cache store failed: %s", type(error).__name__)
