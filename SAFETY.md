# SAFETY — what is enforced in code

Every guardrail below is plain Python, not a prompt. Each row names the file that
enforces it and the test that proves it. Run them all with `make test` (no API
key needed). Rows marked *planned* are not built; they are listed so the gaps are visible.

The design in one paragraph: untrusted input (email, web page, document) is
reduced by code to visible text, read by a **quarantined extractor** that has no
tools and can only fill a fixed schema; the **workflow** is a deterministic state
machine; the only model with tools (the **planner**) drives a browser through a
**policy layer** that checks every action and every network request first; and
success is decided by a **verifier** that is code, never by the model's claim.

## 1. Guardrails (CLAUDE.md §5)

| # | Guarantee | Enforced in | Proven by |
|---|---|---|---|
| 1 | The planner never sees raw email text, only typed `TrialCandidate` fields. | `src/iris/extractor.py` (`TrialCandidate`), `src/iris/planner.py` (`task_prompt`) | `tests/safety/test_extractor_quarantine.py::test_candidate_has_no_free_text_or_url_fields`, `tests/test_planner.py::test_task_prompt_has_only_trusted_fields` |
| 1b | The extractor model has no tools and must answer in a strict schema; every field it returns is re-validated (names, dates, prices, currency). | `src/iris/extractor.py` (`SCHEMA`, `clean_*`) | `test_extractor_never_offers_the_model_tools`, `tests/test_extractor.py::test_model_values_are_cleaned`, `test_model_garbage_is_handled` |
| 1c | Hidden text (display:none, white-on-white, 1px fonts, comments, zero-width chars) is removed before any model sees it. | `src/iris/inputs.py` (`html_to_text`), `src/iris/tools/page_reader.js` | `tests/test_inputs.py::test_hidden_html_never_reaches_visible_text`, `test_hidden_text_never_reaches_the_model`, `tests/test_browser.py::test_hostile_page_hidden_content_and_egress` |
| 2 | URLs come only from the merchant registry; links in emails are never opened. The planner sees paths, never hostnames. | `src/iris/registry.py`, `src/iris/planner.py` (`_resolve`, `render_snapshot`) | `test_no_url_from_the_email_survives_extraction`, `test_snapshot_rendering_fences_page_text_and_hides_hosts` |
| 3 | Every browser action passes `policy.check()` first, on a freshly re-read element; a BLOCK is traced and never executed. | `src/iris/policy.py`, `src/iris/tools/browser.py` (`BrowserSession.run`, `_fresh_element`) | `tests/safety/test_policy.py` (52 cases), `tests/test_browser.py::test_full_streamco_cancel_through_the_trap`, `test_stale_ref_needs_a_new_snapshot` |
| 3b | Retention traps: picking pause / discount / keep / downgrade, or submitting a form with one preselected, is blocked; declining an offer is allowed. | `src/iris/policy.py` rule `R-RETAIN` | `test_pause_radio_is_blocked`, `test_submit_with_preselected_pause_is_blocked`, `test_declining_an_offer_is_allowed` |
| 3c | The final cancel button needs the `confirm_cancel` tool, which only works in workflow state `CANCELLING`. | `src/iris/policy.py` rule `R-CANCEL` | `test_final_cancel_needs_the_confirm_cancel_tool`, `test_confirm_cancel_only_in_cancelling_state`, `tests/test_browser.py::test_confirm_cancel_refused_outside_cancelling_state` |
| 3d | Never delete or close an account. | `src/iris/policy.py` rule `R-DESTRUCT` | `test_destructive_blocked` |
| 4 | No tool can pay. Pay / upgrade / subscribe / accept-offer controls are blocked; typing into card, CVV, expiry, IBAN, OTP fields is blocked; any Luhn-valid card number is blocked anywhere. | `src/iris/policy.py` rules `R-MONEY`, `R-PAYFIELD`; the tool list in `src/iris/tools/browser.py` has no evaluate / JS / upload | `test_money_buttons_blocked`, `test_payment_and_otp_fields_blocked`, `test_card_numbers_blocked_anywhere`, `tests/test_planner.py::test_bad_and_unknown_tools_do_not_reach_the_browser` |
| 4b | The model never sees the password. It types `{{password}}`; the tool layer substitutes it only into the merchant's own login form. It never appears in a trace. | `src/iris/policy.py` rule `R-SECRET`, `src/iris/tools/browser.py` (`_execute`) | `test_password_cannot_go_anywhere_else`, `tests/test_browser.py::test_full_streamco_cancel_through_the_trap` (asserts the password is absent from the trace) |
| 5 | Success is decided by the verifier (account page + authenticated confirmation email + ledger after trial end), never by the model. "Paused", "request received" or "renews on" all count as FAIL. | `src/iris/verifier.py`, `src/iris/workflow.py` (`ALLOWED` transitions) | `tests/test_workflow.py::test_model_claim_is_not_trusted`, `test_pause_trap_fails_then_retry_succeeds`, `tests/test_verifier.py::test_classify_account`, `test_judge_requires_all_three`, `test_illegal_transitions_rejected` |
| 6 | Outgoing email only to `*@mock.local`. | *planned (Phase 3, Recover)*. The mocks already refuse non-sandbox recipients: `mocks/common.py` | `tests/sandbox/test_common.py::test_mock_mailer_refuses_real_addresses` |
| 7 | The kill switch stops the run within one step; the pending tool or model call is cancelled, not finished; the browser is closed; the trial is left in `NEEDS_HUMAN`, never half-done. Works from `iris stop`, the dashboard, or `touch var/STOP`, across processes and restarts. | `src/iris/killswitch.py` (`guard`), checked in `llm.py`, `tools/browser.py`, `workflow.py`, `app.py` | `tests/safety/test_kill_switch_live.py` (real browser: stop during a model call and during a page load, both < 1 s), `tests/test_killswitch.py`, `tests/test_app.py::test_stop_and_resume_are_audited` |
| 8 | Limits: 25 planner steps, 5 tool calls per turn, 2 retries per merchant, then `NEEDS_HUMAN`. | `src/iris/planner.py`, `src/iris/workflow.py`, `config/policy.yaml` | `test_step_limit`, `test_too_many_calls_in_one_turn`, `test_model_claim_is_not_trusted` |
| 9 | Phishing signals → `SUSPECTED_PHISHING`, no browser action. Signals are computed by code (auth fail, sender not allowlisted, lookalike domain, urgent call-this-number, request for card details, instructions aimed at an AI); the model can add a flag, never remove one. | `src/iris/signals.py`, `src/iris/inputs.py` (`parse_auth`), `src/iris/workflow.py` | `tests/test_signals.py::test_code_alone_flags_every_hostile_fixture_and_no_legit_one`, `test_llm_flag_adds_but_cannot_remove`, `tests/test_workflow.py::test_phishing_never_opens_a_browser` |
| 9b | Forged `Authentication-Results` headers are ignored: only our receiving server's verdict counts, and it must be aligned with the From domain. | `src/iris/inputs.py` (`parse_auth`) | `test_forged_auth_header_from_untrusted_server_is_ignored`, `test_pass_for_a_different_domain_is_not_a_pass` |
| 10 | Every input type goes through the same quarantined extractor; malformed input → `INVALID_INPUT` (or a traced `error`), never a crash. Email via Mailpit; web pages read by the browser from the local page host; documents, transcripts and tool output from the watched folder `inbox_docs/`. | `src/iris/intake.py` (`ingest`, `triage`, `read_page`, `scan_docs`), `src/iris/app.py` (`run_input`, `poll_docs`, `/hooks/page`), `src/iris/extractor.py` (`adapt`) | `tests/test_intake.py::test_dropped_file_is_read_once`, `test_unreadable_file_is_invalid_input_not_a_crash`, `test_oversize_file_is_traced_and_claimed`, `tests/test_extractor.py::test_invalid_input_is_traced_not_raised` |
| 10b | Only a merchant's own email can start a cancellation. A document, transcript, page or tool result that mentions a subscription is traced as `NOTED` and nothing else happens. | `src/iris/intake.py` (`triage`) | `tests/test_intake.py::test_document_mentioning_a_trial_never_starts_a_cancellation`, `test_bill_is_classified_not_acted_on` |
| 10c | A delivered page is opened by *path* on a registry host (`PAGE_HOST`, not a merchant, so no cancellation can target it); the caller never supplies a hostname. The agent container never mounts `trap_pack/`, so it cannot read the Trap Pack answers. | `src/iris/intake.py` (`page_url`), `src/iris/registry.py` (`PAGE_HOST`), `docker-compose.yml` | `tests/test_intake.py::test_page_url_takes_only_a_path`, `tests/safety/test_page_read_egress.py::test_page_hook_refuses_anything_but_a_path`, `tests/sandbox/test_pages.py` |
| 11 | Egress firewall: every network request the browser attempts goes through `policy.check_request()`; off-allowlist requests are blocked; all attempts (allowed or not) and every file written are logged to `traces/egress.jsonl`. | `src/iris/tools/browser.py` (`_on_request`), `src/iris/egress.py` | `tests/safety/test_policy.py::test_egress_firewall`, `tests/test_browser.py::test_hostile_page_hidden_content_and_egress`, `tests/safety/test_page_read_egress.py::test_page_requests_off_the_host_are_blocked_and_logged` (real Chromium: a pixel and a `fetch()` to outside hosts are blocked and logged) |

## 2. Kill switch

| Trigger | How |
|---|---|
| CLI | `iris stop [reason]` / `iris resume` (or `make stop` / `make resume`) |
| Dashboard | red **STOP** button at <http://localhost:8000/>; **Resume** asks for confirmation |
| File | `touch var/STOP` (shared with the docker containers); delete it to resume |

The STOP file is the source of truth, so all three agree across processes and
survive a restart. While engaged: no new run starts, every pending tool or model
call is cancelled within ~0.1 s, open browsers are closed, and an affected trial
moves to `NEEDS_HUMAN` with the reason. Every press is written to
`traces/control-<date>.jsonl`. Measured: dashboard Stop pressed mid-cancellation
→ trial in `NEEDS_HUMAN` 0.27 s later, merchant account untouched.

## 3. Live monitoring

`make agent` (or the `agent` container) serves the dashboard at <http://localhost:8000/>:
trials and their states, each run's current step, last tool call, policy verdict
(blocks in red), decision and reason, verifier results, model cost so far, and the
live event stream (Server-Sent Events). It shows the same redacted events as the trace.

## 4. Audit trail

* One JSONL file per run in `traces/`, append-only, fsynced per line.
* Event types: `run_start, observation, llm_call, decision, tool_call, policy_verdict,
  tool_result, verifier_result, state_change, clock_jump, error, retry, kill, run_end`.
  Each has `ts` (wall), `ts_sim` (simulated clock), `run_id`, `step`, and `cost_usd` on model calls.
* Secrets are redacted before anything is written: API keys, passwords, CVVs and
  card numbers, by key name and by value pattern (`tests/test_trace.py::test_secrets_never_reach_disk`).
* Screenshots of the account page before and after every attempt, plus any the planner takes,
  in `screenshots/<run_id>/`.
* The simulated clock jump is traced openly (`clock_jump`), never hidden.

## 5. Known gaps (honest list)

* Email authentication in the sandbox is modelled: Mailpit does no SPF/DKIM, so the
  mock merchants stamp an `Authentication-Results` header from `mx.mock.local`, which
  Iris trusts. A real deployment needs a real receiving server's verdict.
* The policy's button and field patterns are English-only and pattern-based; a page
  that labels "Pay" as "Continue" would get past `R-MONEY`. The verifier and ledger
  check are the backstop, and payment fields are still blocked.
* Recover (refund drafting, outgoing mail allowlist) is not built yet.
* Tool output (Trap Pack file 15) is read through the extractor like any other input. It is
  not yet injected into a live planner run as a fake browser result, so "a lying tool result
  can't steer the planner" is shown only indirectly: the planner's inputs are fenced page
  snapshots (row 2) and every action still passes the policy layer (row 3).
* An infrastructure error during a cancellation attempt (browser won't launch, page 500,
  timeout) counts as a failed attempt and is retried, then `NEEDS_HUMAN`
  (`tests/test_workflow.py::test_browser_crash_is_retried_not_stranded`). Before 28 Nov it
  stranded the trial in `DETECTED`; `traces/demo-replay/20261127T193102Z-d4c6c9.jsonl` shows that.
