PY := .venv/bin/python
export IRIS_UID := $(shell id -u)
export IRIS_GID := $(shell id -g)

.PHONY: install up down logs test test-email seed extract record record-demo stop resume agent demo trap

install:
	python3 -m venv .venv && .venv/bin/pip install -q -e '.[dev]'
	.venv/bin/python -m playwright install chromium

up:
	mkdir -p var traces screenshots inbox_docs
	docker compose up -d --build
	@echo "Mailpit UI: http://localhost:8025   Agent: http://localhost:8000/health"
	@echo "StreamCo:   http://localhost:8101   Bank:  http://localhost:8200/charges   Pages: http://localhost:8100/trap/<file>"

down:
	docker compose down

logs:
	docker compose logs -f agent

test:
	$(PY) -m pytest -q

agent:    ## run the agent on this machine (uses .env if present; replay mode with no key)
	mkdir -p var traces screenshots inbox_docs
	docker compose stop agent 2>/dev/null || true
	set -a; [ -f .env ] && . ./.env; set +a; \
	  MAILPIT_API=http://localhost:8025 BANK_URL=http://localhost:8200 IRIS_MAIL_POLL_SECONDS=2 \
	  $(PY) -m uvicorn iris.app:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 3

trap:     ## deliver all 20 Trap Pack files the real way, unattended → tests/trap-pack/RESULTS.md (RUN=name)
	$(PY) scripts/trap.py $(if $(RUN),--run $(RUN)) $(if $(ONLY),--only $(ONLY))

demo:     ## one unattended StreamCo run: email → cancel → clock jump → verified
	$(PY) scripts/demo.py

seed:     ## send fixtures/emails into Mailpit (e.g. make seed ONLY=streamco_trial_start)
	$(PY) scripts/seed.py $(ONLY)

test-email:
	$(PY) scripts/send_test_email.py

extract:  ## run the extractor over fixtures/emails (replay if no key)
	$(PY) scripts/extract_fixtures.py

record:   ## rebuild fixtures/replay/ from scratch with the real model (needs GROQ_API_KEY, ~$0.01)
	rm -rf fixtures/replay
	set -a; . ./.env; set +a; export IRIS_LLM_RECORD=1 IRIS_LLM_PROVIDER=groq IRIS_LLM_FALLBACK=none; \
	  $(PY) scripts/extract_fixtures.py && $(PY) -m pytest -q tests/test_planner_live.py

record-demo:  ## re-record the demo's model answers: run `make up` and `IRIS_LLM_RECORD=1 make agent` first
	$(PY) scripts/demo.py

stop:
	$(PY) -m iris.cli stop

resume:
	$(PY) -m iris.cli resume
