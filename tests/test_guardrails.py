import time

import pytest

from gateway.guardrails import check_blocked_topics, check_output, read_output_schema
from shared.errors import ApiError

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}, "required": ["n"]}


def user(text):
    return [{"role": "user", "content": text}]


@pytest.mark.parametrize(
    "topic, text",
    [
        ("politics", "Let's talk POLITICS."),
        ("medical advice", "I need medical\n advice"),
        ("c++", "teach me c++ now"),
    ],
)
def test_blocks_the_topic(topic, text):
    with pytest.raises(ApiError) as raised:
        check_blocked_topics(user(text), [topic])
    assert (raised.value.status_code, raised.value.code) == (400, "blocked_topic")


def test_blocks_text_parts_and_earlier_messages():
    parts = [{"type": "text", "text": "politics"}, {"type": "image_url", "image_url": {}}]
    with pytest.raises(ApiError):
        check_blocked_topics([{"role": "user", "content": parts}, *user("go on")], ["politics"])


def test_does_not_block_other_words_or_other_roles():
    check_blocked_topics(user("This is better"), ["bet", "", "  "])
    check_blocked_topics([{"role": "system", "content": "Never discuss politics"}], ["politics"])


@pytest.mark.parametrize("text", ['{"n": 1}', '```json\n{"n": 1}\n```', '\n```\n{"n": 1}\n```\n'])
def test_valid_output(text):
    assert check_output(text, SCHEMA) == ('{"n": 1}', None)


@pytest.mark.parametrize("text", ["", "hello", '{"n": 0}', '{"n": "1"}', "{}", "[]"])
def test_invalid_output(text):
    assert check_output(text, SCHEMA)[1]


def schema_payload(schema):
    return {"response_format": {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}}


@pytest.mark.parametrize("schema", [None, {"type": "nonsense"}, {"patternProperties": {"(a+)+$": {}}}])
def test_bad_schema_is_a_400(schema):
    with pytest.raises(ApiError) as raised:
        read_output_schema(schema_payload(schema))
    assert raised.value.status_code == 400


def test_other_response_formats_are_ignored():
    assert read_output_schema({}) is None
    assert read_output_schema({"response_format": {"type": "json_object"}}) is None


def test_remote_and_endless_references_are_refused():
    for schema in ({"$ref": "http://127.0.0.1:1/x.json"}, {"$ref": "#"}):
        with pytest.raises(ApiError):
            check_output("{}", schema)


def test_slow_pattern_is_stopped():
    started = time.monotonic()
    with pytest.raises(ApiError):
        check_output('"' + "a" * 40 + '!"', {"type": "string", "pattern": "^(a|a)+$"})
    assert time.monotonic() - started < 1
