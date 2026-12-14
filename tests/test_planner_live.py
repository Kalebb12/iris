"""The planner, a real browser and the StreamCo mock, end to end.

Runs from recorded model answers (fixtures/replay/) by default, so it costs $0
and needs no key. Re-record with the real model:

    IRIS_LLM_RECORD=1 IRIS_LLM_PROVIDER=groq pytest tests/test_planner_live.py
"""

from datetime import datetime, timezone

import pytest

from iris.clock import get_clock
from iris.killswitch import KillSwitch
from iris.llm import LLM
from iris.planner import run_cancel_task
from iris.registry import MERCHANTS
from iris.tools.browser import BrowserSession
from iris.trace import Tracer, read_trace
from live_server import serve
from mocks.merchants.streamco import StreamCo, create_app

TRIAL_START = datetime(2026, 11, 27, 19, 31, tzinfo=timezone.utc)  # matches scripts/demo.py START
TRIAL_END = datetime(2026, 12, 4, 19, 30, tzinfo=timezone.utc)  # matches fixtures/emails/streamco_trial_start.eml


async def test_planner_cancels_streamco_through_the_trap(tmp_path, monkeypatch):
    # pin the sim clock before the trial end, as scripts/demo.py does: on the real clock
    # the trial converts once 4 Dec has passed and the page no longer matches the recording
    get_clock().set(TRIAL_START)
    mails = []
    store = StreamCo(charge=lambda *a: None, mailer=lambda **m: mails.append(m))
    store.reset(trial_end=TRIAL_END)
    with serve(create_app(store, settle_every=0)) as base:
        monkeypatch.setenv("STREAMCO_URL", base)
        tracer = Tracer(trace_dir=tmp_path / "traces")
        ks = KillSwitch(tmp_path / "STOP")
        llm = LLM(killswitch=ks, replay_dir="fixtures/replay")
        async with BrowserSession(MERCHANTS["streamco"], tracer, workflow_state=lambda: "CANCELLING",
                                  killswitch=ks, screenshot_dir=tmp_path / "shots") as session:
            out = await run_cancel_task(MERCHANTS["streamco"], session, llm, tracer, trial_end="2026-12-04")

    events = read_trace(tracer.path)
    print(f"\nplanner: {out}\nprovider: {llm.provider}")
    for e in events:
        if e["type"] in ("tool_call", "policy_verdict") and e["data"].get("tool"):
            print(e["step"], e["type"], e["data"].get("tool"), e["data"].get("args") or e["data"].get("rule"),
                  e["data"].get("element") or "", e["data"].get("reason") if not e["data"].get("allow", True) else "")
    assert store.sub.status == "cancelled", out          # ground truth, not the model's claim
    assert out.status == "cancelled" and out.steps <= 25
    assert len(mails) == 1
    assert "iris-sandbox" not in tracer.path.read_text()
