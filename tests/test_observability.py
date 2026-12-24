import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import DataError, OperationalError

from control_plane.chart import LatencyBucket, build_chart, round_up
from gateway.app import connect_to_redis
from gateway.prompts import render_prompt
from gateway.traces import TraceSender
from worker import trace_consumer
from worker.eval_runner import is_correct


async def test_full_queue_drops_and_counts_without_waiting():
    sender = TraceSender(redis=None, queue_size=2)  # not started, so nothing leaves the queue
    for _ in range(5):
        sender.send({})
    assert sender.dropped == 3


async def test_traces_are_counted_as_dropped_when_redis_is_down():
    sender = TraceSender(connect_to_redis("redis://127.0.0.1:1/0"))
    sender.start()
    sender.send({})
    await asyncio.wait_for(sender.stop(), timeout=3)
    assert sender.dropped == 1


def test_prompt_values_are_not_rendered_again():
    assert render_prompt("Hi {{ a }}, {{b}}", {"a": "{{b}}", "b": 2}) == "Hi {{b}}, 2"


@pytest.mark.parametrize("value, top", [(0.4, 1), (1, 1), (3, 5), (12, 20), (740, 1000)])
def test_chart_axis_ends_on_a_round_number(value, top):
    assert round_up(value) == top


def test_chart_line_breaks_where_data_is_missing():
    values = [1, 2, None, 3, None]
    chart = build_chart([LatencyBucket(str(i), value, value) for i, value in enumerate(values)])
    assert [len(segment) for segment in chart["p50"]] == [2, 1]
    assert build_chart([LatencyBucket("", None, None)])["p50"] == []


def test_eval_checks():
    assert is_correct("exact", " Refund. ", "refund")
    assert not is_correct("exact", "It is a refund", "refund")
    assert is_correct("contains", "It is a REFUND", "refund")
    assert not is_correct("exact", "", "refund")


async def test_only_a_bad_trace_is_skipped(monkeypatch):
    stored = []

    async def insert_rows(rows):
        if any(row["request_id"] == "bad" for row in rows):
            raise DataError("INSERT", {}, ValueError("bad value"))
        stored.extend(row["request_id"] for row in rows)

    monkeypatch.setattr(trace_consumer, "insert_rows", insert_rows)
    now = datetime.now(UTC).isoformat()
    await trace_consumer.store([{"request_id": name, "created_at": now} for name in ("a", "bad", "b")])
    assert stored == ["a", "b"]


async def test_traces_are_kept_for_a_retry_when_postgres_is_down(monkeypatch):
    async def insert_rows(rows):
        raise OperationalError("INSERT", {}, ConnectionError("Postgres is restarting"))

    monkeypatch.setattr(trace_consumer, "insert_rows", insert_rows)
    trace = {"request_id": "a", "created_at": datetime.now(UTC).isoformat()}
    with pytest.raises(OperationalError):  # so consume() does not acknowledge it
        await trace_consumer.store([trace])
