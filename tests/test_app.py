from fastapi.testclient import TestClient

from iris import app as app_module
from iris.killswitch import KillSwitch
from iris.trace import read_trace

SUMMARY = {
    "ID": "abc123",
    "MessageID": "<m1@streamco.mock.local>",
    "From": {"Name": "StreamCo", "Address": "no-reply@streamco.mock.local"},
    "Subject": "Your free trial has started",
}


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "killswitch", KillSwitch(tmp_path / "STOP"))
    return TestClient(app_module.app)


def test_webhook_produces_run_start(tmp_path, monkeypatch):
    r = _client(tmp_path, monkeypatch).post("/hooks/mail", json=SUMMARY)
    assert r.status_code == 202
    events = read_trace(tmp_path / "traces" / f"{r.json()['run_id']}.jsonl")
    assert events[0]["type"] == "run_start"
    assert events[0]["data"]["sender"] == "no-reply@streamco.mock.local"
    assert events[-1]["type"] == "run_end"


def test_webhook_refuses_work_when_stopped(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    c.post("/stop")
    r = c.post("/hooks/mail", json=SUMMARY)
    assert r.json()["status"] == "stopped"
    types = [e["type"] for e in read_trace(tmp_path / "traces" / f"{r.json()['run_id']}.jsonl")]
    assert types == ["run_start", "kill", "run_end"]


def test_bad_payload(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    assert c.post("/hooks/mail", content=b"nope").status_code == 400
    assert c.post("/hooks/mail", json=[1, 2]).status_code == 400
