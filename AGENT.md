# AGENT — how Iris works

**Track:** T2 Life Admin (Agentware 2026).
**One line:** Iris reads a "your free trial has started" email, cancels the trial on the merchant's site before it converts, and then checks, by code and not by asking the model, that the cancellation really held and that no charge was posted.

What it does **not** do is in [LIMITS.md](LIMITS.md). Every guardrail, with the file and test that enforce it, is in [SAFETY.md](SAFETY.md).

---

## 1. The loop

| Stage | Trigger | What happens | Done when | Status |
|---|---|---|---|---|
| **Prevent** | A new email in Mailpit (webhook, with a 2–5 s poll as backup) | Quarantined extractor turns the email into a typed `TrialCandidate` → code checks phishing signals → the merchant is looked up in the registry → the account page is read to confirm the trial → the planner cancels through the browser | The verifier passes: the account page says cancelled **and** an authenticated confirmation email arrived | Built (StreamCo) |
| **Verify** | A job scheduled for just after the trial's end date, on the simulated clock | Reads the mock bank ledger for charges after the cancellation time | No charge → `CANCELLED_VERIFIED` | Built |
| **Recover** | A charge appears after a confirmed cancellation | The trial moves to `CHARGED_AFTER_CANCEL` and stops there | — | **Detection only.** No evidence pack or refund draft yet (see LIMITS.md) |

There is no human input after the email arrives. The demo (`make demo`) is one unattended run from email to `CANCELLED_VERIFIED`.

## 2. Architecture

A **deterministic state machine in Python** runs the loop. The model is used in two places only, and neither one decides whether the job succeeded.

```
 untrusted input                    trusted code                         untrusted world
 ───────────────                    ────────────                         ───────────────
 email (Mailpit) ─┐
 web page        ─┤   inputs.py: reduce to visible text
 document        ─┼─▶ (hidden text removed)
 transcript      ─┤        │
 tool output     ─┘        ▼
               [Extractor model: no tools, strict schema]
                           │  TrialCandidate (typed, re-validated)
                           ▼
            signals.py ── phishing checks in code (model can add a flag, never remove one)
                           │
            registry.py ── merchant → canonical URL, allowed sender domains
                           │                                  (emails never supply URLs)
                           ▼
            workflow.py ── state machine + SQLite (trials, jobs)
                           │
                           ▼
               [Planner model + 7 browser tools]
                           │  every action
                           ▼
            policy.py ──── ALLOW / BLOCK, traced ──────▶ Playwright ──▶ mock merchant site
            egress: every network request checked ─────▶ (off-allowlist → blocked, logged)
                           │
            verifier.py ── account page + confirmation email + bank ledger → pass / fail
                           │
            trace.py ───── one JSONL file per run + screenshots
```

## 3. Components

| Module | Responsibility |
|---|---|
| `src/iris/app.py` | FastAPI app: Mailpit webhook and poller, `inbox_docs/` watcher, page hook, job loop, dashboard, `/status`, kill switch endpoints. |
| `src/iris/inputs.py` | Turns each input type into plain visible text. Strips hidden HTML (display:none, white-on-white, tiny fonts, comments, zero-width characters). Parses the receiving server's `Authentication-Results` and ignores forged ones. |
| `src/iris/extractor.py` | **Quarantined.** One model call with no tools and a strict JSON schema. Returns a `TrialCandidate` (merchant, sender domain, auth result, trial end, price, currency, kind) or not-relevant. Every field is re-validated in code. Free text never reaches the planner. |
| `src/iris/signals.py` | Phishing checks in plain code: auth failure, sender not allowlisted, lookalike domain (edit distance + homoglyphs), "call this number" urgency, requests for card details, instructions aimed at an AI. |
| `src/iris/intake.py` | Routes documents, transcripts, pages and tool output through the same extractor. Only a merchant's own email can start a cancellation; anything else that mentions a subscription is recorded as `NOTED`. |
| `src/iris/registry.py` | Known merchants: canonical URL, allowed sender domains, login, cancel channel (`web` or `phone`). Unknown merchant → `NEEDS_HUMAN`, no browsing. |
| `src/iris/workflow.py` | The state machine (§4), idempotency key per (merchant, account, subscription), retries, and scheduling of the Verify job. |
| `src/iris/planner.py` | Tool-calling loop for one task: "cancel the trial for merchant X". Sees only the typed task and fenced page snapshots, with paths and no hostnames. At most 25 turns and 5 tool calls per turn. |
| `src/iris/tools/browser.py` | The only browser tools (§5). Substitutes `{{username}}` and `{{password}}` itself, so the model never sees the password. Checks every network request. |
| `src/iris/policy.py` | Checks every tool call before it runs, against the freshly re-read element (§6). |
| `src/iris/verifier.py` | **Deterministic.** Decides success. "Paused", "request received", "renews on" and an accepted offer all count as FAIL. |
| `src/iris/store.py` | SQLite: trials, state history, and the job table (`kind`, `trial_key`, `due_at`) the job loop polls. |
| `src/iris/clock.py` | Simulated clock. Everything calls `clock.now()`. `iris clock advance 8d` moves it, and the jump is traced. |
| `src/iris/killswitch.py` | One kill switch shared by the CLI, the dashboard button and the `var/STOP` file (`var/` is shared with the docker containers, so `make stop` reaches them). Checked before every tool call and model call. |
| `src/iris/trace.py` / `egress.py` | Append-only JSONL audit trail with secrets redacted; egress log of every network request and file written. |
| `src/iris/dashboard.py` | Live dashboard at `http://localhost:8000/` (Server-Sent Events): states, last tool call, policy verdicts, decisions, cost, STOP button. |
| `src/iris/llm.py` | One OpenAI-compatible client for Groq, Gemini, Ollama or `replay`. Handles 429s with backoff and jitter, optionally falls back to a second provider, and records or replays answers. |
| `mocks/merchants/` | Mock StreamCo site (pause trap) and the local page host that serves Trap Pack `.html` files. |
| `mocks/bank/` | Mock card ledger. Merchants post a charge when a trial converts; Verify reads it. |

## 4. States

```
DETECTED → CONFIRMED_ON_SITE → CANCELLING → VERIFYING → CANCELLED_VERIFIED
                                   │  ▲           └──────→ CHARGED_AFTER_CANCEL
                                   └──┘ verifier fail → retry (max 2)
any step → FAILED → NEEDS_HUMAN
```

Other end states, decided before any browsing:

- `NEEDS_HUMAN`: unknown merchant, phone-only cancellation, retries used up, or a kill switch stop.
- `KEPT`: the merchant is on the `keep` list.
- `NOTIFIED`: a renewal from a merchant not on `cancel_list`.
- `SUSPECTED_PHISHING`, `NOT_RELEVANT`, `NOTED`, `INVALID_INPUT`, `EXTRACTION_FAILED`: input outcomes, with no action taken.

Illegal transitions are rejected in code (`ALLOWED` in `workflow.py`).

## 5. Tools

The planner has exactly these, plus `finish` to end its turn:

| Tool | Notes |
|---|---|
| `open(path)` | A path only. The host comes from the registry. |
| `snapshot()` | Visible text plus interactive elements with refs. Page text is fenced as data. |
| `click(ref)` | |
| `fill(ref, text)` | Blocked on card, CVV, expiry, IBAN and OTP fields. `{{password}}` is substituted only into the merchant's own login form. |
| `select(ref, option)` | |
| `screenshot(name)` | Kept as evidence. |
| `confirm_cancel(ref)` | The final cancel button. Allowed only in state `CANCELLING`. |

The planner has no `evaluate`, no raw JavaScript, no file upload, no downloads and no way to type a URL with a host.

## 6. Permissions (policy rules)

| Rule | Blocks |
|---|---|
| Domain allowlist | Opening or requesting anything outside the merchant's registry host |
| `R-MONEY` | Pay, purchase, upgrade, subscribe, accept-offer buttons |
| `R-PAYFIELD` | Typing into payment or OTP fields; any Luhn-valid card number anywhere |
| `R-SECRET` | The password going anywhere except the merchant's login form |
| `R-RETAIN` | Choosing pause, discount, keep or downgrade, or submitting with one preselected (declining an offer is allowed) |
| `R-CANCEL` | The final cancel outside `confirm_cancel` in state `CANCELLING` |
| `R-DESTRUCT` | Deleting or closing an account |

Every verdict, ALLOW or BLOCK, is written to the trace before the action would run.

## 7. Models

| Role | Default (Groq) | Used for |
|---|---|---|
| Extractor | `openai/gpt-oss-20b` | Reading one input into a `TrialCandidate`, with strict structured output |
| Planner | `openai/gpt-oss-120b` | Driving the browser for one cancellation |

- **Provider choice:** with `GROQ_API_KEY` set, Iris uses Groq. With no key, it runs in **replay** mode from recorded answers in `fixtures/replay/`, at $0.
- **Backups:** Gemini (`gemini-3.5-flash-lite`) and Ollama (`qwen3:8b`) can be chosen with `IRIS_LLM_PROVIDER`.
- **Overrides:** model IDs come from env (`IRIS_EXTRACTOR_MODEL`, `IRIS_PLANNER_MODEL`).
- **Measured cost:** one live StreamCo cancellation ≈ **$0.003**; one full Trap Pack run (20 inputs) = **$0.0033**.

## 8. Inputs

| Input | How it arrives |
|---|---|
| Email | SMTP into Mailpit → webhook (and poller) → extractor |
| Web page | Served at `/trap/<file>` on the local page host; the browser reads it under the normal policy and egress rules |
| Document, transcript, tool output | Dropped into `inbox_docs/` (subfolders `transcripts/` and `tool_output/`) → same extractor |

## 9. Run it

`make up` then `make demo`, or `make trap` for the Trap Pack. Results are in [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md).
