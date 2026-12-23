import json
import logging
import time

import pytest

from shared.redactor import RedactingFormatter, redact_json_text, redact_text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("call 9876543210 now", "call [PHONE] now"),
        ("+919876543210", "[PHONE]"),
        ("+91 98765 43210", "[PHONE]"),
        ("+91-98765-43210", "[PHONE]"),
        ("00919876543210", "[PHONE]"),
        ("09876543210", "[PHONE]"),
        ("987-654-3210", "[PHONE]"),
        ("mail a.b+c@mail.example.co.in.", "mail [EMAIL]."),
        ("PAN ABCDE1234F", "PAN [PAN]"),
        ("aadhaar 2345 6789 0123", "aadhaar [AADHAAR]"),
        ("aadhaar 6234-5678-9012", "aadhaar [AADHAAR]"),
        ("aadhaar 234567890123", "aadhaar [AADHAAR]"),
    ],
)
def test_redacts_pii(text, expected):
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    "text", ["order ORD-1001", "₹2,499.00", "on 2026-12-27", "at 1766500000", "pin 560001"]
)
def test_leaves_other_numbers_alone(text):
    assert redact_text(text) == text


@pytest.mark.parametrize("piece", ["x", "9", "A", "a@", "a.", "9 ", "@a.", "ABCDE1234"])
def test_large_text_is_redacted_quickly(piece):
    """A slow pattern would freeze the gateway for every team."""
    text = piece * (1_000_000 // len(piece))
    started = time.monotonic()
    redact_text(text)
    assert time.monotonic() - started < 3


def test_tool_arguments_stay_valid_json():
    redacted = redact_json_text('{"phone": 9876543210, "order": 1001, "tags": ["a@b.com"]}')
    assert json.loads(redacted) == {"phone": "[PHONE]", "order": 1001, "tags": ["[EMAIL]"]}


def test_log_lines_are_redacted():
    record = logging.LogRecord("x", logging.INFO, "", 0, "user %s", ("9876543210",), None)
    assert RedactingFormatter("%(message)s").format(record) == "user [PHONE]"
