"""Replaces Indian phone numbers, emails, Aadhaar and PAN numbers with placeholders."""

import json
import logging
import re

# Order matters: "+919876543210" must match PHONE before AADHAAR sees its 12 digits.
PII_PATTERNS = [
    # {1,64} is the longest legal name before the @. An unlimited + would take minutes on 1 MB of text.
    ("[EMAIL]", re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")),
    ("[PAN]", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE)),
    # Optional +91 / 0091 / "91 " / 0 prefix, then 10 digits starting 6-9, spaces or dashes allowed.
    ("[PHONE]", re.compile(r"(?<!\d)(?:(?:\+|00)91[ -]?|91[ -]|0)?[6-9](?:[ -]?\d){9}(?!\d)")),
    ("[AADHAAR]", re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
]


def redact_text(text: str) -> str:
    for placeholder, pattern in PII_PATTERNS:
        text = pattern.sub(placeholder, text)
    return text


def redact_json_value(value):
    """Redact every value inside parsed JSON. Numbers too: a phone may be sent as 9876543210."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        redacted = redact_text(str(value))
        return value if redacted == str(value) else redacted
    if isinstance(value, list):
        return [redact_json_value(item) for item in value]
    if isinstance(value, dict):
        return {redact_text(key): redact_json_value(item) for key, item in value.items()}
    return value


def redact_json_text(text: str) -> str:
    """Redact a JSON string and keep it valid JSON. Used for tool-call arguments."""
    try:
        return json.dumps(redact_json_value(json.loads(text)), ensure_ascii=False)
    except json.JSONDecodeError:
        return redact_text(text)


class RedactingFormatter(logging.Formatter):
    """Redacts the finished log line, including any exception traceback."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # Send uvicorn's logs through our handler. httpx would log one line per provider call.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
