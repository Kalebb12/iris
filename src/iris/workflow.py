"""The deterministic workflow: a state machine over SQLite (CLAUDE.md §3, §4).

    DETECTED → CONFIRMED_ON_SITE → CANCELLING → VERIFYING → CANCELLED_VERIFIED
                                        │            └────→ CHARGED_AFTER_CANCEL → RECOVERING
                                        └─(retry)─→ CONFIRMED_ON_SITE
    any step ─→ FAILED → NEEDS_HUMAN

Entry states that end immediately: SUSPECTED_PHISHING (no trial row, no browsing),
NEEDS_HUMAN (unknown merchant, phone-only), KEPT (on the keep list), NOTIFIED
(renewal from a merchant not on the cancel list).

The LLM appears in exactly one place (the planner, inside CANCELLING) and never
decides an outcome: every transition out of CANCELLING is made by the verifier.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import planner as planner_mod
from . import verifier as v
from .clock import get_clock
from .config import PolicyConfig, load
from .extractor import TrialCandidate
from .killswitch import KillSwitch, Stopped
from .registry import MERCHANTS, Merchant, by_name
from .store import Store
from .tools.browser import BrowserSession
from .trace import EventType, Tracer, error_text

ALLOWED: dict[str, set[str]] = {
    "DETECTED": {"CONFIRMED_ON_SITE", "VERIFYING", "NEEDS_HUMAN", "FAILED"},
    "CONFIRMED_ON_SITE": {"CANCELLING", "NEEDS_HUMAN", "FAILED"},
    "CANCELLING": {"VERIFYING", "CONFIRMED_ON_SITE", "NEEDS_HUMAN", "FAILED"},
    "VERIFYING": {"CANCELLED_VERIFIED", "CHARGED_AFTER_CANCEL"},
    "CHARGED_AFTER_CANCEL": {"RECOVERING", "NEEDS_HUMAN"},
    "RECOVERING": {"NEEDS_HUMAN"},
    "FAILED": {"NEEDS_HUMAN"},
}
TERMINAL = {"CANCELLED_VERIFIED", "NEEDS_HUMAN", "KEPT", "NOTIFIED"}

BrowserFactory = Callable[[Merchant, Tracer, Callable[[], str]], AbstractAsyncContextManager[Any]]


class IllegalTransition(RuntimeError):
    pass


def trial_key(merchant: Merchant) -> str:
    """Idempotency key: one subscription per merchant per sandbox account."""
    return f"{merchant.id}:{merchant.login_username}:default"


def billing_passed_at(trial_end: str | None, now: datetime) -> datetime:
    """The earliest moment the charge for ``trial_end`` must have posted.

    A full timestamp is used as is. A bare date (all an email usually gives) says
    nothing about the hour or the merchant's timezone, so wait until that date has
    ended everywhere: 12:00 UTC the next day (UTC-12 is the last zone to finish it).
    No date at all: check now.
    """
    if not trial_end:
        return now
    if len(trial_end) == 10:  # YYYY-MM-DD
        day = datetime.fromisoformat(trial_end).replace(tzinfo=timezone.utc)
        return day + timedelta(days=1, hours=12)
    end = datetime.fromisoformat(trial_end)
    return end if end.tzinfo else end.replace(tzinfo=timezone.utc)


class Workflow:
    def __init__(
        self,
        store: Store,
        make_llm: Callable[[], Any],
        *,
        killswitch: KillSwitch | None = None,
        browser: BrowserFactory | None = None,
        config: PolicyConfig | None = None,
        verifier: Any = v,
    ) -> None:
        self.store = store
        self.make_llm = make_llm
        self.killswitch = killswitch or KillSwitch()
        self.config = config or load()
        self.v = verifier
        self.browser = browser or (lambda m, t, state: BrowserSession(m, t, workflow_state=state, killswitch=self.killswitch))

    # ------------------------------------------------------------ transitions

    def _state(self, key: str) -> str:
        t = self.store.trial(key)
        return t["state"] if t else "NONE"

    def transition(self, key: str, to: str, tracer: Tracer, reason: str, **data: Any) -> None:
        frm = self._state(key)
        if to not in ALLOWED.get(frm, set()):
            raise IllegalTransition(f"{frm} → {to} is not allowed")
        self.store.update_trial(key, state=to, note=reason, data=data or None)
        tracer.emit(EventType.STATE_CHANGE, key=key, **{"from": frm}, to=to, reason=reason)

    def _create(self, key: str, merchant_id: str, state: str, c: TrialCandidate, tracer: Tracer, reason: str) -> bool:
        created = self.store.create_trial(
            key, merchant_id, state, c.kind, c.trial_end.isoformat() if c.trial_end else None,
            str(c.price) if c.price is not None else None, c.currency, data={"source": c.source},
        )
        if created:
            self.store.update_trial(key, note=reason)
            tracer.emit(EventType.STATE_CHANGE, key=key, **{"from": "NONE"}, to=state, reason=reason)
        return created

    # ------------------------------------------------------------ entry point

    async def on_candidate(self, c: TrialCandidate, tracer: Tracer) -> str:
        """Decide what to do with one typed candidate. Returns the resulting state."""
        if c.suspected_phishing:
            tracer.emit(EventType.DECISION, stage="workflow", action="no_browser_action", state="SUSPECTED_PHISHING",
                        reasons=[s.code for s in c.signals])
            return "SUSPECTED_PHISHING"

        merchant = MERCHANTS.get(c.merchant or "") or by_name(c.merchant_name)
        if merchant is None:
            key = f"unknown:{(c.merchant_name or c.sender_domain or 'unknown').lower()}:default"
            self._create(key, "unknown", "NEEDS_HUMAN", c, tracer,
                         f"unknown merchant {c.merchant_name or c.sender_domain!r}: no canonical URL, not browsing")
            return "NEEDS_HUMAN"

        key = trial_key(merchant)
        if c.kind == "cancellation_confirmation":
            if self.store.trial(key):
                self.store.update_trial(key, data={"confirmation_source": c.source})
            tracer.emit(EventType.DECISION, stage="workflow", action="record_evidence", key=key)
            return "EVIDENCE"
        if c.kind == "renewal" and merchant.id not in self.config.cancel_list:
            self._create(key, merchant.id, "NOTIFIED", c, tracer, "renewal from a merchant not on cancel_list: notify only")
            return self._state(key)
        if c.kind not in ("trial_start", "renewal"):
            tracer.emit(EventType.DECISION, stage="workflow", action="none", reason=f"kind {c.kind}")
            return "IGNORED"
        if merchant.id in self.config.keep:
            self._create(key, merchant.id, "KEPT", c, tracer, "merchant is on the keep list")
            return self._state(key)

        if not self._create(key, merchant.id, "DETECTED", c, tracer, f"{c.kind} detected"):
            state = self._state(key)
            tracer.emit(EventType.DECISION, stage="workflow", action="duplicate_ignored", key=key, state=state)
            return state
        if merchant.cancel_channel != "web":
            deadline = c.trial_end.isoformat() if c.trial_end else "unknown"
            self.transition(key, "NEEDS_HUMAN", tracer,
                            f"{merchant.name} cancels by {merchant.cancel_channel} only; cancel before {deadline}")
            return "NEEDS_HUMAN"
        return await self.prevent(key, tracer)

    # ------------------------------------------------------------ Prevent

    async def prevent(self, key: str, tracer: Tracer) -> str:
        trial = self.store.trial(key)
        merchant = MERCHANTS[trial["merchant"]]
        limits = self.config.limits
        try:
            for attempt in range(1, limits.max_retries + 2):
                self.killswitch.check()
                self.store.update_trial(key, attempts=attempt)
                try:
                    done, reasons = await self._attempt(key, merchant, trial, attempt, tracer)
                except (Stopped, IllegalTransition):
                    raise
                except Exception as e:  # browser won't launch, page 500, timeout: a failed attempt, not a crash
                    tracer.emit(EventType.ERROR, stage="prevent", key=key, attempt=attempt, error=error_text(e), retryable=True)
                    done, reasons = None, [f"attempt {attempt} errored: {type(e).__name__}"]
                if done:
                    return done
                if attempt <= limits.max_retries:
                    tracer.emit(EventType.RETRY, key=key, attempt=attempt, reasons=reasons)
                    if self._state(key) == "CANCELLING":
                        self.transition(key, "CONFIRMED_ON_SITE", tracer, "verifier failed; retrying: " + "; ".join(reasons))
                else:
                    self.transition(key, "FAILED", tracer, "; ".join(reasons))
            return self._needs_human(key, tracer, f"cancellation not verified after {limits.max_retries + 1} attempts")
        except Stopped as e:
            # a clean stop: nothing half-finished is left looking like progress
            if "NEEDS_HUMAN" in ALLOWED.get(self._state(key), set()):
                self.transition(key, "NEEDS_HUMAN", tracer, f"stopped by kill switch ({e.reason}); re-check before retrying")
            else:
                self.store.update_trial(key, note=f"stopped by kill switch ({e.reason})")
            raise

    async def _attempt(self, key: str, merchant: Merchant, trial: dict, attempt: int,
                       tracer: Tracer) -> tuple[str | None, list[str]]:
        """One read → cancel → re-read → judge pass. Returns (final state, None) or (None, failure reasons)."""
        limits = self.config.limits
        async with self.browser(merchant, tracer, lambda: self._state(key)) as s:
            before = await self.v.read_account(merchant, s, shot_name=f"before-{attempt}")
        tracer.emit(EventType.VERIFIER_RESULT, check="account_before", attempt=attempt, **before.model_dump())
        if before.status == "cancelled":
            return self._to_verifying(key, tracer, "already cancelled on the merchant's site"), []
        if before.status not in ("trial", "active", "paused"):
            reason = f"could not confirm the subscription on site: {before.status} {before.error or ''}".strip()
            return self._needs_human(key, tracer, reason), []
        if self._state(key) != "CONFIRMED_ON_SITE":
            self.transition(key, "CONFIRMED_ON_SITE", tracer, f"account page shows '{before.status}'")
        self.transition(key, "CANCELLING", tracer, f"attempt {attempt}")

        since = datetime.now(timezone.utc)
        async with self.browser(merchant, tracer, lambda: self._state(key)) as s:
            out = await planner_mod.run_cancel_task(merchant, s, self.make_llm(), tracer,
                                                    trial_end=trial["trial_end"], max_steps=limits.max_steps)
        if out.status == "model_error":
            return self._needs_human(key, tracer, f"model unavailable: {out.reason}"), []
        async with self.browser(merchant, tracer, lambda: self._state(key)) as s:
            after = await self.v.read_account(merchant, s, shot_name=f"after-{attempt}")
        email = await self.killswitch.guard(
            self.v.find_confirmation(merchant, since, wait_seconds=limits.email_wait_seconds))
        result = self.v.judge_cancellation(before, after, email)
        tracer.emit(EventType.VERIFIER_RESULT, check="cancellation", attempt=attempt, passed=result.passed,
                    reasons=result.reasons, account_status=after.status, email=email.model_dump(),
                    planner_claim=out.status, screenshot=after.screenshot)
        if result.passed:
            return self._to_verifying(key, tracer, "verifier: account cancelled + confirmation email",
                                      evidence={"after": after.model_dump(), "email": email.model_dump()}), []
        return None, result.reasons

    def _to_verifying(self, key: str, tracer: Tracer, reason: str, evidence: dict | None = None) -> str:
        now = get_clock().now()
        self.transition(key, "VERIFYING", tracer, reason, cancelled_at=now.isoformat(), evidence=evidence or {})
        trial = self.store.trial(key)
        due = max(billing_passed_at(trial["trial_end"], now), now) + timedelta(hours=self.config.limits.verify_grace_hours)
        self.store.schedule("verify", key, due.isoformat())
        tracer.emit(EventType.DECISION, stage="workflow", action="schedule_verify", key=key, due_at=due.isoformat())
        return "VERIFYING"

    def _needs_human(self, key: str, tracer: Tracer, reason: str) -> str:
        if "NEEDS_HUMAN" not in ALLOWED.get(self._state(key), set()):
            self.transition(key, "FAILED", tracer, reason)
        self.transition(key, "NEEDS_HUMAN", tracer, reason)
        return "NEEDS_HUMAN"

    # ------------------------------------------------------------ Verify (job runner)

    async def run_due_jobs(self) -> list[str]:
        """Run every job whose ``due_at`` has passed on the sim clock. Returns run ids."""
        if self.killswitch.engaged():
            return []
        ran = []
        for job in self.store.due_jobs(get_clock().now().isoformat()):
            tracer = Tracer()
            tracer.emit(EventType.RUN_START, trigger="job", job=job["kind"], key=job["trial_key"], due_at=job["due_at"])
            clock = get_clock()
            if clock.simulated:
                tracer.emit(EventType.CLOCK_JUMP, sim_now=clock.now().isoformat(),
                            offset_hours=round(clock.offset.total_seconds() / 3600, 2))
            status = "error"
            try:
                status = await self._verify(job["trial_key"], tracer) if job["kind"] == "verify" else "unknown_job"
                self.store.finish_job(job["id"], "done")
            except Stopped as e:  # the job stays pending and runs again after resume
                tracer.emit(EventType.KILL, action="job_stopped", reason=e.reason, key=job["trial_key"])
                status = "stopped"
                raise
            except Exception as e:  # bank down etc.: retry in 30 sim-minutes, give up after 5
                tracer.emit(EventType.ERROR, stage="job", error=error_text(e))
                if job["attempts"] >= 4:
                    self.store.finish_job(job["id"], "failed", str(e))
                else:
                    self.store.retry_job(job["id"], (clock.now() + timedelta(minutes=30)).isoformat(), str(e))
            finally:
                tracer.emit(EventType.RUN_END, status=status)
            ran.append(tracer.run_id)
        return ran

    async def _verify(self, key: str, tracer: Tracer) -> str:
        trial = self.store.trial(key)
        if trial is None or trial["state"] != "VERIFYING":
            return trial["state"] if trial else "missing"
        merchant = MERCHANTS[trial["merchant"]]
        cancelled_at = datetime.fromisoformat(trial["data"]["cancelled_at"])
        now = get_clock().now()
        ledger = await self.killswitch.guard(self.v.check_ledger(merchant, after=cancelled_at, now=now))
        self.killswitch.check()  # a Stop pressed during the ledger read leaves the trial in VERIFYING
        tracer.emit(EventType.VERIFIER_RESULT, check="ledger", key=key, ok=ledger.ok, charges=ledger.charges,
                    trial_end=trial["trial_end"], sim_now=now.isoformat())
        if ledger.ok:
            self.transition(key, "CANCELLED_VERIFIED", tracer, "no charge after the trial ended", ledger=ledger.model_dump())
            return "CANCELLED_VERIFIED"
        self.transition(key, "CHARGED_AFTER_CANCEL", tracer, f"{len(ledger.charges)} charge(s) after cancellation",
                        ledger=ledger.model_dump())
        return "CHARGED_AFTER_CANCEL"
