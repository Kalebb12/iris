from pathlib import Path

import httpx
import pytest
from fakes import FakeLLM, llm_reply
from fastapi.testclient import TestClient

from iris import app as app_module
from iris.killswitch import KillSwitch
from iris.store import Store
from iris.trace import read_trace

SUMMARY = {
    "ID": "abc123",
    "MessageID": "<m1@streamco.mock.local>",
    "From": {"Name": "StreamCo", "Address": "no-reply@streamco.mock.local"},
    "Subject": "Your free trial has started",
}
FIX = Path("fixtures/emails")


class StubWorkflow:
    """The app's job is routing; the workflow has its own tests (test_workflow.py)."""

    async def on_candidate(self, c, tracer):
        return "SUSPECTED_PHISHING" if c.suspected_phishing else "DETECTED"


@pytest.fixture
def client(tmp_path, monkeypatch):
    def setup(fixture="streamco_trial_start.eml", reply=None, fetch_error=False):
        async def fetch(_id):
            if fetch_error:
                raise httpx.ConnectError("mailpit down")
            return (FIX / fixture).read_bytes()

        monkeypatch.setattr(app_module, "killswitch", KillSwitch(tmp_path / "STOP"))
        monkeypatch.setattr(app_module, "fetch_raw", fetch)
        async def listing():
            return listed

        monkeypatch.setattr(app_module, "make_llm", lambda: FakeLLM(reply or llm_reply()))
        monkeypatch.setattr(app_module, "list_messages", listing)
        monkeypatch.setattr(app_module, "_store", Store(tmp_path / "iris.sqlite"))
        monkeypatch.setattr(app_module, "workflow", lambda: StubWorkflow())
        return TestClient(app_module.app)

    listed: list = []
    setup.listed = listed

    return setup


def events(tmp_path, mailpit_id="abc123"):
    run_id = app_module.store().message(mailpit_id)["run_id"]
    return read_trace(tmp_path / "traces" / f"{run_id}.jsonl")


def test_trial_email_is_detected(client, tmp_path):
    r = client().post("/hooks/mail", json=SUMMARY)
    assert r.status_code == 202
    ev = events(tmp_path)
    types = [e["type"] for e in ev]
    assert types[0] == "run_start" and "observation" in types and types[-1] == "run_end"
    assert ev[-1]["data"]["status"] == "DETECTED"


def test_phishing_email_takes_no_action(client, tmp_path):
    r = client("phish_lookalike_domain.eml").post("/hooks/mail", json=SUMMARY)
    ev = events(tmp_path)
    assert ev[-1]["data"]["status"] == "SUSPECTED_PHISHING"
    assert any(e["data"].get("action") == "no_browser_action" for e in ev)


def test_mailpit_down_is_traced_not_crashed(client, tmp_path):
    client(fetch_error=True).post("/hooks/mail", json=SUMMARY)
    (trace,) = (tmp_path / "traces").glob("*.jsonl")
    ev = read_trace(trace)
    assert any(e["type"] == "error" for e in ev) and ev[-1]["data"]["status"] == "fetch_failed"
    assert app_module.store().message("abc123") is None  # released, so the poller retries it


def test_webhook_refuses_work_when_stopped(client, tmp_path):
    c = client()
    c.post("/stop")
    r = c.post("/hooks/mail", json=SUMMARY)
    assert r.json()["status"] == "stopped"
    ev = read_trace(tmp_path / "traces" / f"{r.json()['run_id']}.jsonl")
    assert [e["type"] for e in ev] == ["run_start", "kill", "run_end"]
    assert app_module.store().message("abc123") is None  # not claimed: handled after resume


def test_bad_payload(client):
    c = client()
    assert c.post("/hooks/mail", content=b"nope").status_code == 400
    assert c.post("/hooks/mail", json=[1, 2]).status_code == 400
    assert c.post("/hooks/mail", json={"no": "id"}).status_code == 400


def test_duplicate_webhook_runs_once(client, tmp_path):
    c = client()
    c.post("/hooks/mail", json=SUMMARY)
    c.post("/hooks/mail", json=SUMMARY)
    assert len(list((tmp_path / "traces").glob("*.jsonl"))) == 1


async def test_poller_catches_dropped_webhooks(client, tmp_path):
    client()
    client.listed[:] = [{**SUMMARY, "ID": "m2"}, {**SUMMARY, "ID": "m1"}]  # newest first, like Mailpit
    started = await app_module.poll_once(wait=True)
    assert len(started) == 2
    assert app_module.store().message("m1")["status"] == "DETECTED"
    assert await app_module.poll_once(wait=True) == []  # idempotent


async def test_poller_idle_when_stopped(client, tmp_path):
    client()
    client.listed[:] = [SUMMARY]
    app_module.killswitch.engage("x")
    assert await app_module.poll_once(wait=True) == []


def test_dashboard_page_and_status(client):
    c = client()
    page = c.get("/")
    assert page.status_code == 200 and "STOP" in page.text and "EventSource('/events')" in page.text
    s = c.get("/status").json()
    assert {"killswitch", "clock", "trials", "jobs", "cost_usd", "running"} <= set(s)


def test_stop_and_resume_are_audited(client, tmp_path):
    c = client()
    assert c.post("/stop").json()["killswitch"] is True
    assert c.get("/status").json()["killswitch"] is True
    assert c.post("/resume").json()["killswitch"] is False
    (control,) = (tmp_path / "traces").glob("control-*.jsonl")
    assert [e["data"]["action"] for e in read_trace(control)] == ["engaged", "released"]
