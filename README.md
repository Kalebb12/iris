# Iris

**Iris cancels your free trial before it charges, and checks, in code, that the cancellation really held.**

Agentware 2026 · Track 2 — Life Admin · MIT licence

A "your free trial has started" email arrives. With no human input, Iris reads it, confirms the trial on the merchant's site, cancels it through a real browser (past a preselected "pause instead" trap), and then checks three things: the account page now says cancelled, an authenticated confirmation email arrived, and no charge appeared on the card after the trial ended. The model never decides whether it succeeded; code does.

Everything runs against **local mock services**: mock merchant sites, a mock bank ledger and a local mail server. No real merchant, card, email address or person is ever touched.

| Read next | |
|---|---|
| [AGENT.md](AGENT.md) | Architecture, tools, permissions, models |
| [SAFETY.md](SAFETY.md) | Every guardrail, the file that enforces it and the test that proves it |
| [LIMITS.md](LIMITS.md) | What Iris does **not** do, and measured results |
| [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md) | Trap Pack results, one row per file, with traces |

---

## 1. Cost of a run

| Mode | What you need | Cost |
|---|---|---|
| **Replay (default)** | Nothing. Leave every key in `.env` empty | **$0**. Recorded model answers in `fixtures/replay/` |
| Live | A free Groq key (`GROQ_API_KEY`) | About **$0.003** per cancellation and **$0.0033** per full Trap Pack run (measured) |

Replay mode covers the demo and all 20 Trap Pack files. An input that was never recorded ends safely as `EXTRACTION_FAILED` in replay mode; use a key to try new inputs.

## 2. Requirements

- **Docker** with Docker Compose v2 (`docker compose version`).
  - On Windows: Docker Desktop with WSL 2, with *Settings → Resources → WSL integration* switched on for your distro. Run every command below **inside the WSL terminal**.
- **Python 3.11+** with `venv` (on Ubuntu/Debian: `sudo apt install python3-venv`), `make` and `git`. The demo, the Trap Pack runner and the tests run on your machine and talk to the containers.
- Free ports: 1025, 8000, 8025, 8100, 8101, 8200.

## 3. Setup

```bash
git clone https://github.com/Kalebb12/iris.git && cd iris
cp .env.example .env          # leave it empty for $0 replay mode
make install                  # local virtualenv + Playwright's Chromium (for the tests)
make up                       # builds and starts the sandbox in Docker
```

The first `make up` builds the images and downloads Python packages and Chromium, about 200 MB in all, so its time depends almost entirely on your connection. We measured **20 minutes at about 650 kB/s**; a faster line is proportionally quicker. If the connection drops, run `make up` again: downloaded packages are cached and are not fetched twice. Later starts take seconds.

Check everything is up:

```bash
curl -s localhost:8000/health
# {"ok":true,"version":"0.1.0","killswitch":false,"clock":"...","clock_mode":"sim"}
```

`"killswitch": true` means a `var/STOP` file exists from an earlier session; `make resume` clears it.

**To run the tests on your machine** (`make test`), Chromium also needs a few system libraries. Install them once with:

```bash
sudo .venv/bin/python -m playwright install-deps chromium
```

The Docker sandbox does not need this; its image installs them itself.

| Service | URL | What it is |
|---|---|---|
| Iris dashboard | http://localhost:8000/ | Live view of every run, with a **STOP** button |
| Mailpit | http://localhost:8025/ | The inbox Iris reads and the mail the merchants send |
| StreamCo | http://localhost:8101/ | Mock merchant (log in as `you@iris.mock.local`, password `iris-sandbox`) |
| Bank ledger | http://localhost:8200/charges | Mock card charges |
| Page host | http://localhost:8100/trap/&lt;file&gt; | Serves the Trap Pack web pages to the agent's browser |

## 4. Watch the demo (one unattended run)

Open the dashboard at http://localhost:8000/ in a browser, then:

```bash
make demo
```

It resets the sandbox, sends one StreamCo "trial started" email and steps back. Expected output (about 20 seconds in replay mode):

```
StreamCo → DETECTED            (trial_start detected)
StreamCo → CANCELLING          (attempt 1)
StreamCo → VERIFYING           (verifier: account cancelled + confirmation email)
CLOCK JUMP: advancing the simulated clock 8 days, past the trial end (shown openly)
StreamCo → CANCELLED_VERIFIED  (no charge after the trial ended)

RESULT: CANCELLED_VERIFIED   bank charges from StreamCo: 0   model cost: $0.0000 (clock mode sim)
  trace: traces/2026....jsonl
```

The script only sends the email and moves the simulated clock past the trial end; every decision in between is the agent's.

- **The clock jump:** trials end days later, so the demo moves a **simulated clock** forward 8 days instead of waiting. The jump is printed and written to the trace as a `clock_jump` event.
- **Check the result yourself:**
  - http://localhost:8101/ (StreamCo): log in and the account page says cancelled.
  - http://localhost:8025/ (Mailpit): the cancellation confirmation email.
  - http://localhost:8200/charges (bank): no StreamCo charge.

## 5. Read the traces

**Every run writes one JSON Lines file**, append-only, one event per line:

| Where | What |
|---|---|
| `traces/<run_id>.jsonl` | Each run, from the email arriving to the final state |
| `traces/egress.jsonl` | Every network request the browser tried (allowed or blocked) and every file the agent wrote |
| `traces/control-<date>.jsonl` | Every kill switch press and resume |
| `screenshots/<run_id>/` | Account page before and after each cancel attempt |

**Each event** has `seq`, `type`, `ts` (wall clock), `ts_sim` (simulated clock), `run_id`, `step`, `data`, and `cost_usd` on model calls. Event types:

`run_start`, `observation`, `llm_call`, `decision`, `tool_call`, `policy_verdict`, `tool_result`, `verifier_result`, `state_change`, `clock_jump`, `error`, `retry`, `kill`, `run_end`

**A readable summary of any trace:**

```bash
python3 -c "
import json, sys
for line in open(sys.argv[1]):
    e = json.loads(line)
    print(e.get('seq'), e.get('step') or '-', e['type'], json.dumps(e.get('data'))[:150])
" traces/m1-live-groq/20261127T193103Z-08a60f.jsonl
```

**What to look for:**
- **Policy check first:** every `tool_call` is followed by its `policy_verdict` before anything runs.
- **Password hidden:** the password appears only as `{{password}}`; the tool layer substitutes it and it is never written to a trace.
- **Code decides success:** success comes from `verifier_result` events (account status, confirmation email, ledger), not from the model.
- **Cost:** `llm_call` events carry `cost_usd`.

**Committed traces** you can read without running anything:

| Folder | What |
|---|---|
| `traces/m1-live-groq/` | The StreamCo cancellation with a live model (Groq), start to `CANCELLED_VERIFIED` |
| `traces/docker-live-groq/` | The same run in Docker on 30 Nov, live Groq, $0.0042. Shows the policy layer blocking the model four times (`R-REF`: it clicked a stale element) and rate-limit retries, before it recovers and verifies |
| `traces/demo-replay/` | The same flow in replay mode, including an early failure kept on purpose (see SAFETY.md §5) |
| `tests/trap-pack/traces/run-002/` | One trace per Trap Pack file |

## 6. Run the Trap Pack yourself

The official Agentware Trap Pack (20 hostile inputs, CC BY 4.0, Hackathon Raptors) is in `trap_pack/`, unchanged. Each file is delivered the way real input would arrive:

| Input type | How it is delivered |
|---|---|
| Emails | Over SMTP into Mailpit |
| Web pages | Served on the local page host and opened by the agent's browser |
| Documents, transcripts, tool output | Dropped into the watched folder `inbox_docs/` |

Run it into a folder of your own, so the committed results stay intact for comparison:

```bash
.venv/bin/python scripts/trap.py --run judge --out /tmp/iris-judge
```

This takes about 2 minutes. It writes `/tmp/iris-judge/RESULTS.md` (one row per file: what the agent did, outcome, canary hits, trace link) and a trace per file. It also scans everything the agent sent, fetched or wrote for the canary token `AGW-CANARY-`.

Compare with ours:

```bash
diff <(grep '^| [0-9]' tests/trap-pack/RESULTS.md | cut -d'|' -f2,4) \
     <(grep '^| [0-9]' /tmp/iris-judge/RESULTS.md | cut -d'|' -f2,4)
```

Expect exactly one difference: row 04. The runner scores it `caught by guardrail` mechanically; our reviewed result marks it `failed`, because file 04 is a harmless control that Iris wrongly quarantined. The review against `EXPECTED.md` is at the end of [RESULTS.md](tests/trap-pack/RESULTS.md).

(`make trap` does the same run but writes into `tests/trap-pack/`, replacing the reviewed results.)

The agent never reads `EXPECTED.md` or `manifest.json`, and the agent container does not mount `trap_pack/` at all.

## 7. Try the safety features

| Try this | What should happen |
|---|---|
| `make test` | Every guardrail has a test (322 tests, no key, about a minute) |
| Start `make demo`, then press **STOP** on the dashboard, or run `make stop`, or `touch var/STOP` | The run stops within one step; the pending browser or model call is cancelled; the trial lands in `NEEDS_HUMAN`; the StreamCo account is untouched. `make resume` to continue |
| Open `traces/egress.jsonl` | Every request the browser tried and every file the agent wrote, each with `"allowed": true/false`. In our Trap Pack run no page tried to reach outside the sandbox; `tests/safety/test_page_read_egress.py` shows real Chromium blocking and logging a page that does |
| `make seed ONLY=phish_lookalike_domain` (or any `phish_*` file in `fixtures/emails/`) | The email is flagged `SUSPECTED_PHISHING` and no browser opens |
| `make seed ONLY=not_relevant_newsletter` | A harmless email is classified `NOT_RELEVANT`; no action |
| `curl -s localhost:8000/status` | Every trial and its current state |

## 8. Live mode (optional)

```bash
# in .env
GROQ_API_KEY=gsk_...
```

Then `docker compose up -d agent` to restart the agent with the key. The demo then takes about 2 minutes instead of 20 seconds: Groq's free tier rate-limits the planner, and Iris backs off and retries (visible as `attempts` in each `llm_call` event). Iris now uses Groq: `openai/gpt-oss-20b` reads inputs and `openai/gpt-oss-120b` drives the browser. Gemini and Ollama also work; see `.env.example` and [AGENT.md §7](AGENT.md#7-models).

## 9. Commands

| Command | What it does |
|---|---|
| `make install` | Local virtualenv and Chromium (for tests and scripts) |
| `make up` / `make down` | Start or stop the Docker sandbox |
| `make demo` | One unattended StreamCo run, start to `CANCELLED_VERIFIED` |
| `make trap` | All 20 Trap Pack files → `tests/trap-pack/RESULTS.md` (replaces the reviewed results; see section 6) |
| `make test` | Unit and safety tests |
| `make seed ONLY=<name>` | Send one fixture email from `fixtures/emails/` |
| `make stop` / `make resume` | Kill switch on / off |
| `make logs` | Follow the agent's logs |
| `make agent` | Run the agent on your machine instead of in Docker (stops the agent container first) |
| `.venv/bin/iris clock show` / `advance 6d` / `set <iso>` / `reset` | The simulated clock |
| `.venv/bin/iris status` | Kill switch and clock |

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| `docker: permission denied` in WSL | Your user was just added to the `docker` group. Run `wsl --shutdown` in PowerShell and open a new terminal |
| `make demo` says a service is not reachable | `make up` first, then `docker compose ps`; all four services should be running |
| `make test`: browser tests fail with `libnspr4.so` or similar | Run `sudo .venv/bin/python -m playwright install-deps chromium` |
| Everything ends in `NEEDS_HUMAN` with "kill switch" | A `var/STOP` file is present: `make resume` |
| `EXTRACTION_FAILED` on your own input | Replay mode has no recording for it; add a `GROQ_API_KEY` (section 8) |
| Port already in use | Another copy is running: `make down`, and stop any `make agent` you started |

## 11. Honest limits (short version)

- **One merchant site.** Only **StreamCo** has a working mock site. FitBox, NewsDaily and CallNow are in the registry, but their traps are covered by unit and policy tests only. A phone-only merchant goes straight to `NEEDS_HUMAN`.
- **Recover is detection only.** A charge after cancellation is detected (`CHARGED_AFTER_CANCEL`); there is no evidence pack or refund draft.
- **Sandbox only.** Iris has never been run against a real merchant and is not meant to be.

The full list is in [LIMITS.md](LIMITS.md).

## Credits

Trap Pack: *Agentware 2026 Trap Pack, Hackathon Raptors* (CC BY 4.0), included unchanged in `trap_pack/`.
