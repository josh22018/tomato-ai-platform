"""Blocked topics, and checking that a model's answer matches the client's JSON schema."""

import json
import re

import regex
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError, best_match
from jsonschema.validators import extend
from referencing import Registry
from referencing.exceptions import Unresolvable

from shared.errors import ApiError

PATTERN_TIMEOUT_SECONDS = 0.1
CODE_FENCE = re.compile(r"\A\s*```(?:json)?\s*\n(.*)\n\s*```\s*\Z", re.DOTALL)


def message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(part["text"] for part in content if isinstance(part.get("text"), str))
    return content or ""


def check_blocked_topics(messages: list[dict], blocked_topics: list[str]) -> None:
    """Whole words only, ignoring case, so blocking "bet" does not block "better"."""
    user_text = "\n".join(message_text(message) for message in messages if message["role"] == "user")
    for topic in blocked_topics:
        words = [re.escape(word) for word in topic.split()]
        if words and re.search(rf"(?<!\w){r'\s+'.join(words)}(?!\w)", user_text, re.IGNORECASE):
            raise ApiError(
                400,
                f"This request mentions a topic that is blocked for your team: {topic}",
                "invalid_request_error",
                "blocked_topic",
            )


def check_pattern(validator, pattern, value, schema):
    """The schema comes from the client. A malicious pattern could run for hours, so it gets a time limit."""
    if not isinstance(value, str):
        return
    try:
        if not regex.search(pattern, value, timeout=PATTERN_TIMEOUT_SECONDS):
            yield ValidationError(f"{value!r} does not match {pattern!r}")
    except (TimeoutError, regex.error) as error:
        raise invalid_schema(f"the pattern {pattern!r} is invalid or too slow") from error


SchemaValidator = extend(Draft202012Validator, {"pattern": check_pattern})


def read_output_schema(payload: dict) -> dict | None:
    """The JSON schema the answer must match, or None if the client did not ask for one."""
    response_format = payload.get("response_format")
    if not isinstance(response_format, dict) or response_format.get("type") != "json_schema":
        return None
    schema = (response_format.get("json_schema") or {}).get("schema")
    if not isinstance(schema, dict):
        raise invalid_schema("response_format.json_schema.schema is missing")
    if '"patternProperties"' in json.dumps(schema):
        raise invalid_schema("patternProperties is not supported")
    try:
        SchemaValidator.check_schema(schema)
    except SchemaError as error:
        raise invalid_schema(error.message) from error
    return schema


def check_output(text: str, schema: dict) -> tuple[str, str | None]:
    """Returns (JSON text, problem). The problem is None if the answer matches the schema."""
    fenced = CODE_FENCE.match(text)  # models often wrap JSON in ```json ... ```
    json_text = fenced.group(1) if fenced else text
    try:
        value = json.loads(json_text)
    except json.JSONDecodeError as error:
        return json_text, f"The answer is not valid JSON: {error}"

    # The empty registry stops jsonschema from downloading a "$ref" that points to a URL.
    validator = SchemaValidator(schema, registry=Registry())
    try:
        error = best_match(validator.iter_errors(value))
    except (Unresolvable, RecursionError) as failure:
        raise invalid_schema("a $ref cannot be resolved") from failure
    if error is None:
        return json_text, None
    return json_text, f"At {error.json_path}: {error.message}"


def add_repair_request(payload: dict, answer: str, problem: str) -> dict:
    instruction = f"That answer is invalid. {problem}\nReply with only the corrected JSON."
    return {
        **payload,
        "messages": [
            *payload["messages"],
            {"role": "assistant", "content": answer},
            {"role": "user", "content": instruction},
        ],
    }


def invalid_schema(reason: str) -> ApiError:
    return ApiError(400, f"Invalid JSON schema: {reason}", "invalid_request_error", "invalid_request")
