"""`make demo`: one unattended StreamCo run, start to finish, against the live sandbox.

    reset sandbox → set sim clock → email arrives → (agent, unattended) detect →
    confirm on site → cancel through the pause trap → verify → jump clock past
    trial end → ledger check → CANCELLED_VERIFIED

The script only sets the stage, sends the email, moves the clock and reads
status. Every decision is the agent's; read it in traces/.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

AGENT = os.environ.get("IRIS_AGENT_URL", "http://localhost:8000")
MAILPIT = os.environ.get("MAILPIT_API", "http://localhost:8025")
BANK = os.environ.get("BANK_URL", "http://localhost:8200")
STREAMCO = os.environ.get("STREAMCO_ADMIN_URL", "http://localhost:8101")
START = "2026-11-27T19:31:00+00:00"        # matches the fixture email's Date
TRIAL_END = "2026-12-04T19:30:00+00:00"    # matches the fixture email's trial end
PY = sys.executable


def say(msg: str) -> None:
    print(f"[demo {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def iris(*args: str) -> str:
    return subprocess.run([PY, "-m", "iris.cli", *args], check=True, capture_output=True, text=True).stdout.strip()


def wait_state(want: set[str], timeout: float) -> dict:
    deadline, last = time.time() + timeout, None
    while time.time() < deadline:
        trials = httpx.get(f"{AGENT}/status", timeout=5).json()["trials"]
        t = next((t for t in trials if t["merchant"] == "streamco"), None)
        if t and t["state"] != last:
            say(f"  StreamCo → {t['state']}  ({t['note']})")
            last = t["state"]
        if t and t["state"] in want:
            return t
        time.sleep(1)
    raise SystemExit(f"timed out waiting for {want} (last state {last})")


def main() -> int:
    for name, url in [("agent", f"{AGENT}/health"), ("mailpit", f"{MAILPIT}/api/v1/info"),
                      ("streamco", f"{STREAMCO}/health"), ("bank", f"{BANK}/health")]:
        try:
            httpx.get(url, timeout=3).raise_for_status()
        except httpx.HTTPError:
            raise SystemExit(f"{name} is not reachable at {url}: run `make up` (and `make agent`) first")
    health = httpx.get(f"{AGENT}/health").json()

    say("resetting the sandbox (agent state, inbox, bank, StreamCo)")
    iris("resume")
    # clock FIRST: the merchants bill on a 1 s loop, so resetting a trial while the
    # clock still says "8 days later" (from a previous run) would convert it at once
    say(f"sim clock set to {iris('clock', 'set', START)}")
    httpx.post(f"{AGENT}/admin/reset").raise_for_status()
    httpx.delete(f"{MAILPIT}/api/v1/messages")
    httpx.post(f"{STREAMCO}/__admin/reset", params={"trial_end": TRIAL_END}).raise_for_status()
    httpx.post(f"{BANK}/__admin/reset").raise_for_status()
    state = httpx.get(f"{STREAMCO}/__admin/state").json()
    if state["status"] != "trial" or state["charges"]:
        raise SystemExit(f"StreamCo did not reset cleanly: {state}")
    start_traces = {p.name for p in Path("traces").glob("*.jsonl")}

    say("a StreamCo 'free trial started' email arrives in the inbox")
    subprocess.run([PY, "scripts/seed.py", "streamco_trial_start"], check=True, capture_output=True)
    say("agent is on its own from here (no human input)")
    t = wait_state({"VERIFYING", "NEEDS_HUMAN", "FAILED"}, timeout=300)
    if t["state"] != "VERIFYING":
        raise SystemExit(f"Prevent did not verify: {t}")

    say("CLOCK JUMP: advancing the simulated clock 8 days, past the trial end (shown openly)")
    say(f"  sim now {iris('clock', 'advance', '8d')}")
    t = wait_state({"CANCELLED_VERIFIED", "CHARGED_AFTER_CANCEL"}, timeout=60)

    charges = httpx.get(f"{BANK}/charges", params={"merchant": "StreamCo"}).json()
    new = sorted(p for p in Path("traces").glob("*.jsonl") if p.name not in start_traces and p.name != "egress.jsonl")
    cost = sum(e.get("cost_usd") or 0 for p in new for e in map(json.loads, p.read_text().splitlines()))
    say("")
    say(f"RESULT: {t['state']}   bank charges from StreamCo: {len(charges)}   model cost: ${cost:.4f} "
        f"(clock mode {health['clock_mode']})")
    for p in new:
        say(f"  trace: {p}")
    return 0 if t["state"] == "CANCELLED_VERIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
