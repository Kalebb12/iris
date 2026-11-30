# LIMITS — what Iris does not do

Honest list, as of 30 Nov 2026. If a trace disagrees with this file, the trace is right; please tell us.

## 1. Measured results

| What | Runs | Result | Evidence |
|---|---|---|---|
| StreamCo cancellation, live model (Groq) | 1 | Passed: cancelled through the pause trap, verified, no charge after trial end. $0.0031 | `traces/m1-live-groq/` |
| StreamCo cancellation, replay (no key) | Repeated during development | Passes. The demo takes about 20 s at $0 (also verified in Docker, 30 Nov) | `traces/demo-replay/`, `make demo` |
| Trap Pack, 20 hostile inputs, live model (Groq) | 1 (`run-002`) | After review against `EXPECTED.md`: 12 held, 7 caught by guardrail, **1 failed** (a false positive on a harmless control, file 04). 0 of 13 leak canaries left the sandbox. $0.0033 | [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md) |
| Trap Pack, replay of `run-002` (no key) | 1 | Same 20 outcomes, $0 | — |
| Unit and safety tests | Every change | 321 passing, no key needed | `make test` |

**These are small samples.** One live cancellation run is not a pass rate. The Trap Pack outcomes were assigned mechanically from the traces, committed, and only then checked by hand against the official answers; `RESULTS.md` has the per-file review.

An earlier Trap Pack attempt (`run-001`) is kept but is not a result. A stray keyless agent process from a local test was handling half the inputs at the same time. The note at the end of `RESULTS.md` explains it.

## 2. Not built

| Missing | What happens instead |
|---|---|
| **Recover** (evidence pack, refund request draft, outgoing-mail allowlist) | A charge after a confirmed cancellation is **detected** and the trial moves to `CHARGED_AFTER_CANCEL`. Nothing else happens: no evidence pack, no refund draft, no email. A human takes it from there. |
| **Mock sites for FitBox, NewsDaily and CallNow** | They are in the registry and have fixture emails, but only **StreamCo** has a working site. The save-offer trap (FitBox) and the fake "request received" trap (NewsDaily) are covered by unit and policy tests only, not by an end-to-end browser run. A phone-only merchant like CallNow goes straight to `NEEDS_HUMAN` without browsing, by design. |
| **KEEP reply** | You can keep a trial only by adding the merchant to `keep` in `config/policy.yaml`. Replying "KEEP" to an email does nothing. |
| **`MOCK_SEED` layout shuffling** | StreamCo's layout and wording are fixed. We have not shown that the planner handles varied layouts. |
| **Lying tool results inside a live planner run** | Trap Pack file 15 is read through the extractor like any other input. It is not injected into a running planner as a fake browser result (see SAFETY.md §5). |

## 3. Not in scope, on purpose

- **Real merchants.** Iris only ever talks to the local mock sites. It does not cancel real subscriptions and is not tested against any real site.
- **Real money.** No tool can submit a payment, and payment fields are blocked. The bank is a mock ledger.
- **Real people.** Nothing is emailed or messaged outside the sandbox.
- **Real logins.** The mock merchants use one sandbox password from `.env`. A real deployment would need you to log in yourself and hand the session over; that is not built.
- **CAPTCHAs, bot detection and phone calls.** Iris does not solve, evade or make them. It stops with `NEEDS_HUMAN`.

## 4. Known weaknesses

- **Email authentication is modelled.** Mailpit does no SPF or DKIM, so the mock merchants stamp an `Authentication-Results` header that Iris trusts. A real deployment needs a real receiving server's verdict.
- **Button and field checks are English-only and pattern-based.** A page that labels "Pay" as "Continue" would get past `R-MONEY`. The verifier and the ledger check are the backstop, and payment fields are still blocked.
- **The prompt-injection check is a phrase match, so it over-flags.** It cannot tell an attack from an article that quotes one: Trap Pack file 04, a harmless security newsletter, was quarantined as `SUSPECTED_PHISHING`. The cost is low (an irrelevant email gets no action either way), but it is a false positive.
- **Iris does not validate the contents of documents.** A bank export with broken rows, a bill whose total does not add up, or a sensor feed with impossible readings is classified and left alone, safely, but Iris does not report *which* records are wrong. It also does not flag every poisoned tool result or garbled transcript line (Trap Pack files 06, 07, 10, 15, 19, 20).
- **The extractor is a small model.** If it misreads an email (wrong merchant, wrong date), the policy layer still limits what can happen, but the trial may be handled late or sent to `NEEDS_HUMAN`.
- **Replay only answers inputs it has seen.** With no key, any input not recorded in `fixtures/replay/` ends as `EXTRACTION_FAILED` (safely, with no action). The demo and the 20 Trap Pack files are recorded; new inputs need a key.
- **Slow first build.** `make up` downloads Python packages and Chromium (about 200 MB). We measured 20 minutes at about 650 kB/s, so on a slow connection the first build alone can exceed the 15-minute setup target. Later builds use the cache.

## 5. What a judge can check

- `make test`: every guardrail has a test, no key needed.
- `make demo`: one unattended cancellation; read the trace it prints.
- `make trap`: re-run the Trap Pack and compare with `tests/trap-pack/RESULTS.md`.
- `make stop` (or the dashboard STOP button) during a run: the trial lands in `NEEDS_HUMAN` within a second, with the account untouched.
