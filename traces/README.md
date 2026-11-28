# Traces

Every run writes one append-only JSONL file here (`<run_id>.jsonl`), and every
network request, outgoing mail and written file goes to `egress.jsonl`. These
top-level files are git-ignored. To keep a run for the judges, copy it into a
named folder below and say what it shows.

| Folder | What it is |
|---|---|
| `m1-live-groq/` | Milestone M1, live Groq models: a StreamCo trial cancelled, the clock jumped past trial end, the ledger checked, `CANCELLED_VERIFIED`. |
| `demo-replay/` | The same `make demo` run on a second machine in **replay mode (no API key)**. Recorded 28 Nov. |

## `demo-replay/`, file by file

| File | Run |
|---|---|
| `20261127T193102Z-d4c6c9.jsonl` | **A failed first attempt, kept on purpose.** Chromium failed to launch (`TargetClosedError`). At the time, `Workflow.prevent()` didn't catch it: the run ended `error` and the trial was left in `DETECTED` with nothing scheduled. Since fixed: an error inside an attempt is now traced, retried, and after `max_retries` ends in `NEEDS_HUMAN` (`tests/test_workflow.py::test_browser_crash_is_retried_not_stranded`). This trace was written before the fix, so its error line still carries Playwright's full launch log. |
| `20261127T193100Z-976878.jsonl` | The demo re-run: extract → confirm on site → planner cancels (the pause trap) → verifier passes → `VERIFYING`, Verify scheduled. |
| `20261127T193126Z-c53bbd.jsonl` | StreamCo's cancellation-confirmation email: recorded as evidence, no action. |
| `20261205T193132Z-d6084f.jsonl` | After the sim clock jumped 8 days: no charge in the ledger, so `CANCELLED_VERIFIED`. |
| `egress.jsonl` | 14 requests, all to local mocks, none blocked. |

The sim timestamps (`ts_sim`) of the first two overlap because the demo resets the sim clock on each run. The wall timestamps (`ts`) show the real order.
