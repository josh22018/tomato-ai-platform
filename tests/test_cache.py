import pytest

from gateway.cache import build_cache_key, meaningful_words
from scripts.cache_pairs import DIFFERENT

PAYLOAD = {"messages": [{"role": "system", "content": "Be brief"}, {"role": "user", "content": "Hello"}]}


def key(team_id=1, target="route:default", max_temperature=0.0, **changes):
    return build_cache_key(team_id, target, {**PAYLOAD, **changes}, max_temperature)


@pytest.mark.parametrize("first, second", DIFFERENT)
def test_questions_with_different_answers_never_match(first, second):
    assert meaningful_words(first) != meaningful_words(second)


@pytest.mark.parametrize(
    "first, second",
    [
        ("What is the capital of France?", "what's the capital of france"),
        ("What is your refund policy?", "Can you explain your refund policy?"),
        ("How do I reset my password?", "How can I reset my password?"),
    ],
)
def test_rephrased_questions_match(first, second):
    assert meaningful_words(first) == meaningful_words(second)


@pytest.mark.parametrize("first, second", [("Is 5+3 right?", "Is 5-3 right?"), ("I use C", "I use C++")])
def test_symbols_matter(first, second):
    assert meaningful_words(first) != meaningful_words(second)


def test_scope_separates_everything_that_can_change_the_answer():
    system = {"role": "system", "content": "Be rude"}
    question = PAYLOAD["messages"][-1]
    keys = [
        key(),
        key(team_id=2),
        key(target="model:x"),
        key(max_tokens=5),
        key(reasoning_effort="high"),
        key(response_format={"type": "json_object"}),
        key(messages=[system, question]),
        key(messages=[question]),
    ]
    assert len({k.scope_hash for k in keys}) == len(keys)


def test_when_the_cache_is_skipped():
    assert key(temperature=0) is not None
    assert key(temperature=0.5) is None
    assert key(temperature=0.5, max_temperature=0.7) is not None
    assert key(tools=[{"type": "function"}]) is None
    assert key(messages=[{"role": "tool", "content": "x"}]) is None
    assert key(messages=[{"role": "user", "content": "x" * 501}]) is None
