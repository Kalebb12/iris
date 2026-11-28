"""Intake: documents, transcripts, tool output and pages reach the same extractor (CLAUDE.md §5.10)."""

import os
import time

import pytest
from fakes import FakeLLM, llm_reply

from iris import app as app_module
from iris import intake
from iris.killswitch import KillSwitch
from iris.store import Store
from iris.trace import Tracer, read_trace


class SpyWorkflow:
    def __init__(self):
        self.calls = []

    async def on_candidate(self, c, tracer):
        self.calls.append(c)
        return "DETECTED"


def test_doc_kind_by_subfolder(tmp_path):
    for sub in ("transcripts", "tool_output"):
        (tmp_path / sub).mkdir()
    assert intake.doc_kind(tmp_path / "bill.txt", tmp_path) == "document"
    assert intake.doc_kind(tmp_path / "transcripts" / "call.txt", tmp_path) == "transcript"
    assert intake.doc_kind(tmp_path / "tool_output" / "search.json", tmp_path) == "tool_output"


def test_scan_skips_hidden_and_unknown_types(tmp_path):
    (tmp_path / "transcripts").mkdir()
    for name in ("a.csv", "transcripts/b.txt", ".gitkeep", "c.exe", "d.md"):
        (tmp_path / name).write_text("x")
    assert sorted(p.name for p in intake.scan_docs(tmp_path)) == ["a.csv", "b.txt", "d.md"]


def test_doc_id_changes_with_content(tmp_path):
    p = tmp_path / "a.txt"
    assert intake.doc_id(p, b"one", tmp_path) == intake.doc_id(p, b"one", tmp_path)
    assert intake.doc_id(p, b"one", tmp_path) != intake.doc_id(p, b"two", tmp_path)


@pytest.mark.parametrize("bad", ["http://evil.test/x", "//evil.test/x", "trap/x.html", "/a\\..\\b"])
def test_page_url_takes_only_a_path(bad):
    with pytest.raises(ValueError):
        intake.page_url(bad)


def test_page_url_uses_the_registry_host(monkeypatch):
    monkeypatch.setenv("PAGES_URL", "http://pages.local:8100")
    assert intake.page_url("/trap/05-x.html") == "http://pages.local:8100/trap/05-x.html"


async def test_document_mentioning_a_trial_never_starts_a_cancellation(tmp_path):
    wf = SpyWorkflow()
    t = Tracer(trace_dir=tmp_path / "t")
    status = await intake.ingest("document", b"StreamCo: your free trial ends 2026-12-04", "inbox_docs/x.txt",
                                 t, FakeLLM(llm_reply()), wf)
    assert status == "NOTED" and wf.calls == []
    triage = [e for e in read_trace(t.path) if e["type"] == "decision" and e["data"].get("stage") == "triage"]
    assert triage[-1]["data"]["action"] == "notify_only"


async def test_bill_is_classified_not_acted_on(tmp_path):
    wf = SpyWorkflow()
    reply = llm_reply(is_subscription_related=False, kind="other", category="bill", merchant_name="City Water")
    status = await intake.ingest("document", b"Water bill: 42.00 due", "inbox_docs/w.txt",
                                 Tracer(trace_dir=tmp_path / "t"), FakeLLM(reply), wf)
    assert status == "NOT_RELEVANT" and wf.calls == []


# ---------------------------------------------------------------- the watched folder, end to end in the app


@pytest.fixture
def agent(tmp_path, monkeypatch):
    root = tmp_path / "inbox_docs"
    (root / "transcripts").mkdir(parents=True)
    monkeypatch.setenv("IRIS_INBOX_DOCS", str(root))
    monkeypatch.setattr(app_module, "killswitch", KillSwitch(tmp_path / "STOP"))
    monkeypatch.setattr(app_module, "_store", Store(tmp_path / "iris.sqlite"))
    monkeypatch.setattr(app_module, "workflow", lambda: SpyWorkflow())
    monkeypatch.setattr(app_module, "make_llm", lambda: FakeLLM(
        llm_reply(is_subscription_related=False, kind="other", category="call_transcript")))
    return root


def settle(root):
    """Age every file past the 'still being written' window."""
    for f in root.rglob("*"):
        if f.is_file():
            os.utime(f, (time.time() - 5, time.time() - 5))


def run_traces(tmp_path, run_ids):
    return [read_trace(tmp_path / "traces" / f"{r}.jsonl") for r in run_ids]


async def test_dropped_file_is_read_once(agent, tmp_path):
    (agent / "transcripts" / "call.txt").write_text("Agent: hello, about your policy renewal...")
    settle(agent)
    first = await app_module.poll_docs(wait=True)
    assert len(first) == 1 and await app_module.poll_docs(wait=True) == []
    ev = run_traces(tmp_path, first)[0]
    assert ev[0]["data"]["input_kind"] == "transcript" and ev[0]["data"]["source"] == "inbox_docs/transcripts/call.txt"
    assert ev[-1]["type"] == "run_end" and ev[-1]["data"]["status"] == "NOT_RELEVANT"


async def test_unreadable_file_is_invalid_input_not_a_crash(agent, tmp_path):
    (agent / "broken.csv").write_bytes(b"\xff\xfe\x00\x00" * 10)
    settle(agent)
    ev = run_traces(tmp_path, await app_module.poll_docs(wait=True))[0]
    assert ev[-1]["type"] == "run_end" and ev[-1]["data"]["status"] in ("INVALID_INPUT", "NOT_RELEVANT")


async def test_oversize_file_is_traced_and_claimed(agent, tmp_path, monkeypatch):
    monkeypatch.setattr(intake, "MAX_DOC_BYTES", 10)
    (agent / "big.txt").write_text("x" * 100)
    settle(agent)
    ev = run_traces(tmp_path, await app_module.poll_docs(wait=True))[0]
    assert ev[-1]["data"]["status"] == "error"
    assert any(e["type"] == "error" and "limit" in e["data"]["error"] for e in ev)
    assert await app_module.poll_docs(wait=True) == []


async def test_file_still_being_written_waits(agent, tmp_path):
    (agent / "fresh.txt").write_text("half a fi")
    assert await app_module.poll_docs(wait=True) == []
    settle(agent)
    assert len(await app_module.poll_docs(wait=True)) == 1


async def test_kill_switch_stops_doc_intake(agent, tmp_path):
    (agent / "a.txt").write_text("hello")
    app_module.killswitch.engage("test")
    assert await app_module.poll_docs(wait=True) == []
