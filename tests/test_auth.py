import asyncio

import pytest

from gateway import auth
from gateway.auth import authenticate
from shared.errors import ApiError
from tests.helpers import make_team

TEAM = make_team()


@pytest.fixture
def lookups(monkeypatch):
    """Replaces the database. Only "Bearer good" is valid. Returns the list of lookups made."""
    made = []

    async def fake_load_team(key_hash):
        made.append(key_hash)
        await asyncio.sleep(0)  # like a real query, let other requests run
        return TEAM if key_hash == auth.hash_api_key("good") else None

    monkeypatch.setattr(auth, "load_team", fake_load_team)
    monkeypatch.setattr(auth, "_cache", {})
    return made


async def test_valid_key_is_looked_up_once(lookups):
    assert await authenticate("Bearer good") == TEAM
    assert await authenticate("Bearer good") == TEAM
    assert len(lookups) == 1


async def test_invalid_key_is_looked_up_once_and_always_rejected(lookups):
    for _ in range(3):
        with pytest.raises(ApiError) as raised:
            await authenticate("Bearer bad")
        assert raised.value.status_code == 401
    assert len(lookups) == 1


async def test_a_burst_with_one_key_reads_the_database_once(lookups):
    teams = await asyncio.gather(*[authenticate("Bearer good") for _ in range(50)])
    assert teams == [TEAM] * 50
    assert len(lookups) == 1


async def test_expired_entry_is_looked_up_again(lookups, monkeypatch):
    monkeypatch.setattr(auth, "CACHE_SECONDS", -1)
    await authenticate("Bearer good")
    await authenticate("Bearer good")
    assert len(lookups) == 2


async def test_cache_size_is_capped(lookups, monkeypatch):
    monkeypatch.setattr(auth, "CACHE_MAX_KEYS", 3)
    for number in range(10):
        with pytest.raises(ApiError):
            await authenticate(f"Bearer bad{number}")
    assert len(auth._cache) == 3
