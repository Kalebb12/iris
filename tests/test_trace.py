import json
import threading

import pytest

from iris.trace import EventType, Tracer, read_trace, redact


def test_events_are_appended_in_order(tmp_path):
    t = Tracer(run_id="r1", trace_dir=tmp_path)
    t.emit(EventType.RUN_START, subject="hi")
    t.emit("tool_call", tool="click", target="#cancel")
    events = read_trace(t.path)
    assert [e["seq"] for e in events] == [1, 2]
    assert [e["type"] for e in events] == ["run_start", "tool_call"]
    assert events[1]["data"] == {"tool": "click", "target": "#cancel"}
    assert events[0]["ts_sim"] is not None  # sim clock is the test default


def test_step_and_cost_fields(tmp_path):
    t = Tracer(trace_dir=tmp_path)
    e = t.emit(EventType.LLM_CALL, step=3, cost_usd=0.00012345678, model="m")
    assert e["step"] == 3 and e["cost_usd"] == 0.000123
    assert "cost_usd" not in t.emit(EventType.OBSERVATION)


def test_unknown_event_type_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        Tracer(trace_dir=tmp_path).emit("made_up")


@pytest.mark.parametrize(
    "payload",
    [
        {"api_key": "gsk_live_abc"},
        {"headers": {"Authorization": "Bearer abcdefghijklmnop"}},
        {"form": {"password": "hunter2", "cvv": "123"}},
        {"note": "my key is gsk_ABCDEFGHIJKLMNOPQRSTUVWX123"},
        {"note": "card 4242 4242 4242 4242 exp 12/29"},
        {"fields": [{"card_number": "5555555555554444"}]},
    ],
)
def test_secrets_never_reach_disk(tmp_path, payload):
    t = Tracer(trace_dir=tmp_path)
    t.emit(EventType.TOOL_CALL, **payload)
    raw = t.path.read_text()
    for secret in ["gsk_", "abcdefghijklmnop", "hunter2", '"123"', "4242 4242", "5555555555554444"]:
        assert secret not in raw


def test_non_card_numbers_are_kept():
    # an order ID that fails Luhn must survive
    assert redact({"order": "order 1234567890123"}) == {"order": "order 1234567890123"}
    assert redact({"amount": 9.99, "token": None}) == {"amount": 9.99, "token": None}


def test_listener_gets_event_and_broken_listener_is_harmless(tmp_path):
    seen = []
    unsub_ok = Tracer.subscribe(seen.append)
    unsub_bad = Tracer.subscribe(lambda e: 1 / 0)
    try:
        Tracer(trace_dir=tmp_path).emit(EventType.DECISION, action="cancel", password="x")
    finally:
        unsub_ok(), unsub_bad()
    assert seen and seen[0]["data"]["password"] == "[REDACTED]"


def test_concurrent_writes_produce_valid_lines(tmp_path):
    t = Tracer(trace_dir=tmp_path)
    threads = [threading.Thread(target=lambda: [t.emit("tool_call", i=i) for i in range(50)]) for _ in range(4)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    lines = t.path.read_text().splitlines()
    assert len(lines) == 200
    assert sorted(json.loads(l)["seq"] for l in lines) == list(range(1, 201))
