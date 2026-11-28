"""CLAUDE.md §5.7: Stop mid-run cancels the pending call; nothing finishes after Stop."""

import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from iris.clock import get_clock
from iris.config import Limits, PolicyConfig
from iris.extractor import TrialCandidate
from iris.killswitch import KillSwitch, Stopped
from iris.llm import LLM
from iris.registry import MERCHANTS
from iris.store import Store
from iris.trace import Tracer, read_trace
from iris.workflow import Workflow, trial_key
from live_server import serve
from mocks.merchants.streamco import StreamCo, create_app

KEY = trial_key(MERCHANTS["streamco"])


class SlowClient:
    """An OpenAI-compatible client whose answer takes 30 s (a hung provider)."""

    def __init__(self, first=None):
        self.started = asyncio.Event()
        self.finished = False
        self.first = list(first or [])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kw):
        if self.first:
            return self.first.pop(0)
        self.started.set()
        await asyncio.sleep(30)
        self.finished = True


def tool_reply(name, **args):
    msg = {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args)}}]}
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", model_dump=lambda **k: msg))],
                           usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))


@pytest.fixture
def world(tmp_path, monkeypatch):
    store = StreamCo(charge=lambda *a: None, mailer=lambda **m: None)
    app = create_app(store, settle_every=0)

    @app.get("/test/slow")
    async def slow():
        await asyncio.sleep(30)
        return "too late"

    with serve(app) as base:
        monkeypatch.setenv("STREAMCO_URL", base)
        yield store, tmp_path


async def _run_and_stop(world, client, wait_for):
    store, tmp = world
    ks = KillSwitch(tmp / "STOP")
    llm = LLM("groq", killswitch=ks, client=client, fallback=None, replay_dir=tmp / "r")
    wf = Workflow(Store(tmp / "db.sqlite"), lambda: llm, killswitch=ks,
                  config=PolicyConfig(cancel_list=["streamco"], limits=Limits(email_wait_seconds=0)))
    tracer = Tracer(trace_dir=tmp / "traces")
    end = (get_clock().now() + timedelta(days=7)).date()
    cand = TrialCandidate(source_kind="email", source="m", kind="trial_start", merchant="streamco",
                          merchant_name="StreamCo", sender_domain="streamco.mock.local", auth_result="pass", trial_end=end)
    run = asyncio.create_task(wf.on_candidate(cand, tracer))
    await asyncio.wait_for(wait_for(), timeout=30)
    t0 = time.monotonic()
    ks.engage("judge pressed stop")
    with pytest.raises(Stopped):
        await asyncio.wait_for(run, timeout=5)
    return time.monotonic() - t0, wf, tracer


async def test_stop_cancels_a_pending_model_call(world):
    client = SlowClient()
    elapsed, wf, tracer = await _run_and_stop(world, client, client.started.wait)
    assert elapsed < 1.0 and not client.finished
    assert wf.store.trial(KEY)["state"] == "NEEDS_HUMAN" and "kill switch" in wf.store.trial(KEY)["note"]
    assert world[0].sub.status == "trial"  # nothing was cancelled behind our back either


async def test_stop_cancels_a_pending_browser_action(world):
    client = SlowClient(first=[tool_reply("open", url="/test/slow")])
    tracer_box = {}

    async def page_load_started():
        while True:
            for p in (world[1] / "traces").glob("*.jsonl"):
                if "/test/slow" in p.read_text():
                    tracer_box["p"] = p
                    return
            await asyncio.sleep(0.05)

    elapsed, wf, tracer = await _run_and_stop(world, client, page_load_started)
    assert elapsed < 1.0
    ev = read_trace(tracer.path)
    kills = [e for e in ev if e["type"] == "kill"]
    assert kills and kills[0]["data"]["action"] == "tool_call_cancelled" and kills[0]["data"]["tool"] == "open"
    opens = [e for e in ev if e["type"] == "tool_result" and e["data"]["tool"] == "open" and "/test/slow" in json.dumps(e)]
    assert opens == []  # the slow page never "finished"
    assert wf.store.trial(KEY)["state"] == "NEEDS_HUMAN"
