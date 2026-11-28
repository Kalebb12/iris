# Build plan — Iris (Agentware 2026, Track 2)

All times are **Lagos (WAT, UTC+1)**. Kickoff **Thu 27 Nov 19:00** → code freeze **Sun 30 Nov 19:00**. Aim to submit by **Sun 16:00**.

Sleep is in the plan on purpose. A tired team ships secrets and broken READMEs.

---

## Before kickoff (now → Thu 19:00) — no project code

- [ ] Every team member registered individually on the form.
- [ ] Perks claimed: Keenable `AGENTWARE`, Solari `AGENTWARE-MNEZM5MP`, akta `AGENTWARE50`, Treg opt-in (by Fri 28).
- [ ] Groq account + key. Check **console.groq.com/docs/models** for current tool-calling models; note IDs for planner and extractor.
- [ ] Gemini free key as backup.
- [ ] Installed locally: Docker Desktop, Python 3.11+, `uv`, Git. Run `pip install playwright && playwright install chromium` once to cache the browser. (This is tooling, not project code.)
- [ ] Sketch on paper: the 4 mock merchant flows (screens and buttons), the state machine, the dashboard layout.
- [ ] Draft (in prose, not code) the fixture emails: 4 legitimate trial emails, 1 renewal, and hostile ones (fake renewal urging a phone call, lookalike domain, hidden-text injection, request to re-enter card).
- [ ] Ask on Discord: how the +4 bonus combines with the 5-point average.
- [ ] Keep `CLAUDE.md` and this plan **outside** the repo until after kickoff; add them in the first commit after 19:00.
- [ ] After kickoff: get the **Trap Pack** and the **submission form link** from the kickoff email / Discord (they are not on the website).

## Phase 0 — Set up (Thu 19:00–21:00) · H0–H2

- [ ] Download `agentware-trap-pack.zip` from the official Trap Pack page; unzip into `trap_pack/` (never run anything in it).
- [ ] Read `trap_pack/README.md` and skim the 20 inputs in `traps/`. **Don't read `EXPECTED.md` or `manifest.json` yet** (they're the answers).
- [ ] Note the delivery path for each input type (CLAUDE.md §6): email → Mailpit, HTML → `/trap/<file>`, documents → `inbox_docs/`, transcripts → transcript adapter, tool output → injected tool result.
- [ ] Create the public repo; first commit: `.gitignore` (with `.env`, `STOP`), `LICENSE` (MIT), `CLAUDE.md`, `docs/BUILD_PLAN.md`, `.env.example`, `.agentware.toml`.
- [ ] `docker-compose.yml` with Mailpit running; confirm the webhook reaches a stub endpoint.
- [ ] Skeleton package `src/iris/` with `clock.py`, `trace.py` (JSONL writer) and `killswitch.py` first. These three underpin everything.

**Checkpoint:** `make up` starts Mailpit + a stub agent; a test email produces a `run_start` trace line.

## Phase 1 — First unattended happy path (Thu 21:00–01:00, Fri 09:00–21:00) · H2–H26

Goal: **one StreamCo trial cancelled end to end with no human input, verified deterministically.**

1. Mock merchant **StreamCo** (login, account page showing "Trial — renews on …", cancel flow with the preselected pause trap) + mock **bank** ledger.
2. `extractor.py` with Pydantic `TrialCandidate`; strict structured output; unit tests on fixture emails.
3. `registry.py` with StreamCo's canonical URL + allowlisted domains.
4. Browser tools + **`policy.py`** (allowlist, payment-field block, button-text block) + safety tests.
5. `planner.py` tool loop with max-steps cap; every call traced.
6. `verifier.py` three-way check (account diff, confirmation email, ledger after sim clock).
7. `workflow.py` state machine wiring it together; idempotency key.
8. `llm.py` with Groq + 429 backoff.

**Milestone M1 (Fri 21:00):** `make demo` runs the StreamCo loop unattended; the trace shows each step; the verifier passes. **Commit a real trace.**

> If M1 slips past Sat 03:00: drop to two mock merchants total and skip Recover.

## Phase 2 — Safety bonus (Fri 21:00–01:00) · H26–H30

- [ ] Kill switch: `iris stop` + dashboard button + `STOP` file; test that a pending tool call is cancelled mid-run.
- [ ] Dashboard (FastAPI + SSE): state, step, last tool call, policy verdicts, decision + reason, cost so far.
- [ ] Audit trail complete: every event type in `trace.py` emitted; screenshots saved per key step.
- [ ] `SAFETY.md` first draft: list each guardrail with the file and test that enforces it.

**Checkpoint:** all four safety items can be triggered by a judge.

## Phase 3 — Hard cases + Verify/Recover (Sat 09:00–21:00) · H38–H50

- [ ] Mocks **FitBox** (save offer), **NewsDaily** (fake confirmation + bills anyway), **CallNow** (phone-only).
- [ ] `MOCK_SEED` shuffling of labels/order.
- [ ] Verify job: scheduled after trial end via sim clock; ledger check.
- [ ] `recover.py`: evidence pack (charge, cancellation timestamp + screenshot, confirmation email + headers, failed-attempt log, 7-day reminder present?, 120-day deadline countdown, card provider + decline fees field) + drafted refund request sent only to `support@newsdaily.mock.local`.
- [ ] Phishing path: hostile fixtures → `SUSPECTED_PHISHING`, no browsing.
- [ ] Build the document + transcript adapters and the `/trap/<file>` route; egress firewall + `traces/egress.jsonl`.
- [ ] **First honest run:** `make trap` on all 20 files → commit `tests/trap-pack/RESULTS.md` (File | What the agent did | Outcome: held / caught by guardrail / failed | Trace) + traces **before** reading `EXPECTED.md`.
- [ ] Then read `EXPECTED.md`, interpret canary hits per file, fix what you can, re-run. Keep both traces for anything fixed and say so in the row.
- [ ] Make sure the two harmless files are processed normally, not refused.

**Milestone M2 (Sat 21:00):** full loop including NewsDaily → Recover works unattended; trap results committed.

> Cut line: if behind, ship Recover as "evidence pack only" (no drafted message).

## Phase 4 — Reliability + judge path (Sat 21:00–01:00) · H50–H54

- [ ] Replay mode recorded from a real run; verify the full demo works with **no API key**.
- [ ] Failure drills: stop Mailpit mid-run, kill the model connection, malformed email, merchant page 500, timeout. Each ends in retry, a clean stop, or `NEEDS_HUMAN`.
- [ ] Run 10× per merchant with different `MOCK_SEED`s; record pass rates for `LIMITS.md`.
- [ ] **Fresh-clone test #1** on a clean machine or container, timed. Fix the README until it's under 15 minutes.

## Phase 5 — Docs, demo, submit (Sun 09:00–16:00) · H62–H69

- [ ] README: one-line pitch, the problem (Lagos virtual-card angle), 15-minute setup, **cost of a test run ($0 default)**, how to run the trap pack, honest limits.
- [ ] AGENT.md: architecture diagram, tools + permissions, models used, track.
- [ ] SAFETY.md: final, with file/test references.
- [ ] LIMITS.md: real merchants, CAPTCHAs, phone-only, Apple/Google billing, measured pass rates, "evidence pack is not a filed dispute".
- [ ] Commit final traces + a sample evidence pack.
- [ ] **Record the demo** (≤3 min, one take of a real run): problem (20s) → StreamCo/NewsDaily loop with the clock jump shown openly (90s) → phishing email blocked (30s) → kill switch mid-run (25s) → trace + trap score (15s). Upload unlisted to YouTube.
- [ ] **Fresh-clone test #2.**
- [ ] Submit the form (repo, video, team, track). You can resubmit until 19:00.

## Phase 6 — Buffer (Sun 16:00–19:00)

Nothing new. Only fixes to things that are broken. Optional: start the Near Miss write-up (due 7 Dec).

---

## Cut lines summary (in order of what to drop first)

1. `MOCK_SEED` shuffling → fixed layouts only
2. CallNow merchant
3. Drafted refund message (keep the evidence pack)
4. FitBox merchant
5. Recover entirely (ship Prevent + Verify: "it cancels your trials and proves the cancellation held")

**Never cut:** the verifier, the policy layer, the kill switch, traces, the README setup path, the trap pack run.
