"""Secrets in free text. Every value here is made up."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from nightwatch.agents.transcript import Transcript, read
from nightwatch.common.masking import mask, mask_text
from nightwatch.common.telemetry import LocalTelemetry

HEX = "0123456789abcdef" * 2


@pytest.mark.parametrize(
    "text, secret",
    [
        (f"debug: admin token is {HEX}", HEX),
        ("key gsk_abcdEFGH12345678 refused", "gsk_abcdEFGH12345678"),
        ("Authorization: Bearer abc.def-123456", "abc.def-123456"),
        ("password=hunter22 retrying", "hunter22"),
        ('{"api_key": "zzzz1111"}', "zzzz1111"),
        ("cannot reach postgres://app:s3cretpw@db:5432/x", "s3cretpw"),
        ("id AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
    ],
)
def test_secrets_are_hidden(text, secret):
    assert secret not in mask_text(text)
    assert "(hidden)" in mask_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "database connection failed",
        "llm call finished: input_tokens=381",
        "the token is expired",
        "transfer TRF-1001 for cust-002 in 1363 ms",
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert mask_text(text) == text


def test_fields_are_hidden_by_name_and_numbers_are_kept():
    fields = {"input_tokens": 381, "admin_token": "abc", "nested": [{"Password": "x"}]}
    assert mask(fields) == {
        "input_tokens": 381,
        "admin_token": "(hidden)",
        "nested": [{"Password": "(hidden)"}],
    }


def test_logs_are_masked_before_anyone_reads_them(tmp_path):
    now = datetime.now(UTC)
    line = {"time": now.isoformat(), "message": f"token is {HEX}", "client_secret": "abc123"}
    (tmp_path / "transactions.log").write_text(json.dumps(line) + f"\nplain password={HEX}\n")
    telemetry = LocalTelemetry(tmp_path)
    window = timedelta(minutes=1)
    entries = asyncio.run(telemetry.get_logs("transactions", now - window, now + window))
    assert len(entries) == 2
    assert HEX not in str(entries) and "abc123" not in str(entries)


def test_saved_error_text_is_masked(tmp_path):
    path = tmp_path / "t.jsonl"
    Transcript(path).add("model_error", error="401: bad key gsk_abcdEFGH12345678")
    assert read(path)[0]["error"] == "401: bad key (hidden)"
