import asyncio

from iris.dashboard import Hub, sse
from iris.trace import EventType, Tracer


async def test_hub_fans_out_redacted_events_and_totals_cost(tmp_path):
    hub = Hub()
    hub.attach(asyncio.get_running_loop())
    q, backlog = hub.subscribe()
    Tracer(trace_dir=tmp_path).emit(EventType.LLM_CALL, cost_usd=0.002, api_key="gsk_secret")
    await asyncio.sleep(0.01)
    e = q.get_nowait()
    assert e["type"] == "llm_call" and e["data"]["api_key"] == "[REDACTED]"
    assert abs(hub.cost_usd - 0.002) < 1e-9
    hub.unsubscribe(q)


async def test_slow_client_drops_old_events_instead_of_blocking(tmp_path):
    hub = Hub()
    hub.attach(asyncio.get_running_loop())
    q, _ = hub.subscribe()
    t = Tracer(trace_dir=tmp_path)
    for i in range(600):
        t.emit(EventType.OBSERVATION, i=i)
    await asyncio.sleep(0.05)
    assert q.qsize() == 500 and q.get_nowait()["data"]["i"] == 100


async def test_new_client_gets_backlog(tmp_path):
    hub = Hub()
    Tracer(trace_dir=tmp_path).emit(EventType.RUN_START, subject="x")
    _, backlog = hub.subscribe()
    assert backlog[-1]["data"]["subject"] == "x"


def test_sse_format():
    assert sse({"a": 1}) == 'data: {"a": 1}\n\n'
