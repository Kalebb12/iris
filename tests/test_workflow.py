import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from iris import planner as planner_mod
from iris import verifier as real_v
from iris.clock import get_clock
from iris.config import Limits, PolicyConfig
from iris.extractor import TrialCandidate
from iris.killswitch import KillSwitch, Stopped
from iris.planner import PlannerOutcome
from iris.signals import Signal
from iris.store import Store
from iris.trace import Tracer, read_trace
from iris.verifier import AccountReading, EmailEvidence, LedgerResult
from iris.workflow import IllegalTransition, Workflow, billing_passed_at, trial_key
from iris.registry import MERCHANTS


def cand(merchant="streamco", kind="trial_start", **kw):
    end = (get_clock().now() + timedelta(days=7)).date()
    base = dict(source_kind="email", source="m1", kind=kind, merchant=merchant, merchant_name=merchant,
                sender_domain=f"{merchant}.mock.local", auth_result="pass", trial_end=end, price=Decimal("9.99"), currency="USD")
    base.update(kw)
    return TrialCandidate(**base)


class FakeVerifier:
    """Scripted account readings; ledger and email configurable."""

    def __init__(self, readings, email=True, ledger_ok=True, ledger_error=None):
        self.readings, self.email, self.ledger_ok, self.ledger_error = list(readings), email, ledger_ok, ledger_error
        self.judge_cancellation = real_v.judge_cancellation

    async def read_account(self, merchant, session, shot_name=""):
        return AccountReading(status=self.readings.pop(0))

    async def find_confirmation(self, merchant, since, wait_seconds=0):
        return EmailEvidence(found=self.email)

    async def check_ledger(self, merchant, after, now, bank_url=None):
        if self.ledger_error:
            raise self.ledger_error
        return LedgerResult(ok=self.ledger_ok, charges=[] if self.ledger_ok else [{"amount": 9.99}], checked_at=now.isoformat())


@pytest.fixture
def make(tmp_path, monkeypatch):
    planner_calls = []

    def build(readings=(), planner_status="cancelled", config=None, browser_failures=0, **vkw):
        async def fake_planner(merchant, session, llm, tracer, trial_end=None, max_steps=None):
            planner_calls.append(merchant.id)
            return PlannerOutcome(status=planner_status, reason="", steps=3, tool_calls=5, blocked=0,
                                  retryable=planner_status == "model_error")

        monkeypatch.setattr(planner_mod, "run_cancel_task", fake_planner)
        browsers = []

        @asynccontextmanager
        async def browser(m, t, state):
            browsers.append(state())
            if len(browsers) <= browser_failures:
                raise RuntimeError("BrowserType.launch: Target closed\nBrowser logs:\n/home/someone/.cache/chrome ...")
            yield SimpleNamespace()

        wf = Workflow(Store(tmp_path / "db.sqlite"), lambda: None, killswitch=KillSwitch(tmp_path / "STOP"),
                      browser=browser, config=config or PolicyConfig(cancel_list=["streamco"], limits=Limits(email_wait_seconds=0)),
                      verifier=FakeVerifier(readings, **vkw))
        return wf, Tracer(trace_dir=tmp_path / "t"), planner_calls, browsers

    return build


KEY = trial_key(MERCHANTS["streamco"])


async def test_prevent_then_verify_happy_path(make):
    wf, t, calls, _ = make(["trial", "cancelled"])
    assert await wf.on_candidate(cand(), t) == "VERIFYING"
    (job,) = wf.store.jobs()
    assert job["kind"] == "verify" and await wf.run_due_jobs() == []  # not due yet
    get_clock().advance(timedelta(days=8))
    (run_id,) = await wf.run_due_jobs()
    assert wf.store.trial(KEY)["state"] == "CANCELLED_VERIFIED"
    ev = read_trace(Tracer(run_id=run_id).path)
    assert any(e["type"] == "clock_jump" for e in ev) and any(e["data"].get("check") == "ledger" for e in ev)
    states = [e["data"]["to"] for e in read_trace(t.path) if e["type"] == "state_change"]
    assert states == ["DETECTED", "CONFIRMED_ON_SITE", "CANCELLING", "VERIFYING"]


async def test_charge_after_cancel(make):
    wf, t, _, _ = make(["trial", "cancelled"], ledger_ok=False)
    await wf.on_candidate(cand(), t)
    get_clock().advance(timedelta(days=8))
    await wf.run_due_jobs()
    assert wf.store.trial(KEY)["state"] == "CHARGED_AFTER_CANCEL"


async def test_model_claim_is_not_trusted(make):
    # planner says "cancelled" every time, but the account page still shows a trial
    wf, t, calls, _ = make(["trial", "trial"] * 3)
    assert await wf.on_candidate(cand(), t) == "NEEDS_HUMAN"
    assert len(calls) == 3 and wf.store.trial(KEY)["attempts"] == 3


async def test_pause_trap_fails_then_retry_succeeds(make):
    wf, t, calls, _ = make(["trial", "paused", "paused", "cancelled"])
    assert await wf.on_candidate(cand(), t) == "VERIFYING"
    ev = read_trace(t.path)
    assert any(e["type"] == "retry" for e in ev)
    assert [e["data"]["passed"] for e in ev if e["data"].get("check") == "cancellation"] == [False, True]


async def test_missing_confirmation_email_is_a_fail(make):
    wf, t, _, _ = make(["trial", "cancelled"] * 3, email=False)
    assert await wf.on_candidate(cand(), t) == "NEEDS_HUMAN"


async def test_phishing_never_opens_a_browser(make):
    wf, t, calls, browsers = make([])
    c = cand(signals=[Signal(code="lookalike_domain", detail="x")])
    assert await wf.on_candidate(c, t) == "SUSPECTED_PHISHING"
    assert calls == [] and browsers == [] and wf.store.trials() == []


async def test_unknown_merchant_and_phone_only_need_a_human(make):
    wf, t, calls, browsers = make([])
    assert await wf.on_candidate(cand(merchant=None, merchant_name="GymCorp"), t) == "NEEDS_HUMAN"
    assert await wf.on_candidate(cand("callnow"), t) == "NEEDS_HUMAN"
    assert "phone" in wf.store.trial(trial_key(MERCHANTS["callnow"]))["note"]
    assert calls == [] and browsers == []


async def test_duplicate_email_is_idempotent(make):
    wf, t, calls, _ = make(["trial", "cancelled"])
    await wf.on_candidate(cand(), t)
    assert await wf.on_candidate(cand(source="m2"), t) == "VERIFYING"
    assert len(calls) == 1 and len(wf.store.jobs()) == 1


async def test_keep_list_and_notify_only_renewals(make):
    wf, t, calls, _ = make([], config=PolicyConfig(keep=["fitbox"], cancel_list=[]))
    assert await wf.on_candidate(cand("fitbox"), t) == "KEPT"
    assert await wf.on_candidate(cand("streamco", kind="renewal"), t) == "NOTIFIED"
    assert calls == []


async def test_renewal_on_cancel_list_is_cancelled(make):
    wf, t, calls, _ = make(["active", "cancelled"])
    assert await wf.on_candidate(cand(kind="renewal"), t) == "VERIFYING"


async def test_already_cancelled_on_site(make):
    wf, t, calls, _ = make(["cancelled"])
    assert await wf.on_candidate(cand(), t) == "VERIFYING" and calls == []


async def test_site_unreachable_needs_human(make):
    wf, t, calls, _ = make(["unreachable"])
    assert await wf.on_candidate(cand(), t) == "NEEDS_HUMAN" and calls == []


async def test_model_down_needs_human(make):
    wf, t, _, _ = make(["trial"], planner_status="model_error")
    assert await wf.on_candidate(cand(), t) == "NEEDS_HUMAN"


async def test_kill_switch_stops_prevent(make):
    wf, t, calls, _ = make(["trial", "cancelled"])
    wf.killswitch.engage("judge")
    with pytest.raises(Stopped):
        await wf.on_candidate(cand(), t)
    assert calls == [] and "kill switch" in wf.store.trial(KEY)["note"]
    assert await wf.run_due_jobs() == []


async def test_confirmation_email_is_recorded_not_acted_on(make):
    wf, t, calls, _ = make(["trial", "cancelled"])
    await wf.on_candidate(cand(), t)
    assert await wf.on_candidate(cand(kind="cancellation_confirmation", source="m9"), t) == "EVIDENCE"
    assert wf.store.trial(KEY)["data"]["confirmation_source"] == "m9" and len(calls) == 1


async def test_bank_down_retries_the_job(make):
    wf, t, _, _ = make(["trial", "cancelled"], ledger_error=ConnectionError("bank down"))
    await wf.on_candidate(cand(), t)
    get_clock().advance(timedelta(days=8))
    await wf.run_due_jobs()
    (job,) = wf.store.jobs()
    assert job["status"] == "pending" and job["attempts"] == 1 and "bank down" in job["last_error"]
    assert wf.store.trial(KEY)["state"] == "VERIFYING"


async def test_ledger_check_waits_until_the_billing_day_has_passed(make):
    # the email gives only a date; the merchant may bill at any hour of it, in any zone
    wf, t, _, _ = make(["trial", "cancelled"])
    c = cand()
    await wf.on_candidate(c, t)
    (job,) = wf.store.jobs()
    day = datetime.combine(c.trial_end, time(), tzinfo=timezone.utc)
    assert datetime.fromisoformat(job["due_at"]) == day + timedelta(days=1, hours=12 + 1)  # + 1 h grace
    get_clock().set(day + timedelta(hours=23, minutes=59))  # late on the billing day: too early
    assert await wf.run_due_jobs() == []


def test_billing_passed_at_uses_an_exact_time_when_known():
    now = datetime(2026, 11, 27, tzinfo=timezone.utc)
    assert billing_passed_at("2026-12-04T19:30:00+00:00", now) == datetime(2026, 12, 4, 19, 30, tzinfo=timezone.utc)
    assert billing_passed_at("2026-12-04", now) == datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    assert billing_passed_at(None, now) == now


async def test_kill_switch_during_ledger_wait_leaves_state_alone(make):
    wf, t, _, _ = make(["trial", "cancelled"], ledger_ok=False)
    await wf.on_candidate(cand(), t)
    get_clock().advance(timedelta(days=8))

    async def slow_ledger(merchant, after, now, bank_url=None):
        wf.killswitch.engage("judge drill")  # Stop pressed while the bank is being read
        await asyncio.sleep(5)
        return LedgerResult(ok=False, charges=[{"amount": 9.99}], checked_at=now.isoformat())

    wf.v.check_ledger = slow_ledger
    started = asyncio.get_running_loop().time()
    with pytest.raises(Stopped):
        await wf.run_due_jobs()
    assert asyncio.get_running_loop().time() - started < 1  # cancelled, not waited out
    assert wf.store.trial(KEY)["state"] == "VERIFYING"
    (job,) = wf.store.jobs()
    assert job["status"] == "pending" and job["attempts"] == 0  # runs again after resume
    kills = [e for p in Tracer().dir.glob("*.jsonl") for e in read_trace(p) if e["type"] == "kill"]
    assert kills and kills[0]["data"]["action"] == "job_stopped"


def test_illegal_transitions_rejected(make):
    wf, t, _, _ = make([])
    wf.store.create_trial(KEY, "streamco", "DETECTED", "trial_start", None, None, None)
    with pytest.raises(IllegalTransition):
        wf.transition(KEY, "CANCELLED_VERIFIED", t, "skipping the verifier")


async def test_browser_crash_is_retried_not_stranded(make):
    """A browser that won't launch once is one failed attempt; the next attempt cancels."""
    wf, t, _, _ = make(["trial", "cancelled"], browser_failures=1)
    assert await wf.on_candidate(cand(), t) == "VERIFYING"
    events = read_trace(t.path)
    err = next(e for e in events if e["type"] == "error")
    assert err["data"]["stage"] == "prevent" and err["data"]["retryable"]
    assert "Browser logs" not in err["data"]["error"]  # first line only: no local paths in traces
    assert any(e["type"] == "retry" for e in events)


async def test_browser_always_crashing_needs_human(make):
    wf, t, calls, _ = make([], browser_failures=99)
    assert await wf.on_candidate(cand(), t) == "NEEDS_HUMAN"
    assert calls == []
    assert wf.store.trial(KEY)["attempts"] == wf.config.limits.max_retries + 1
