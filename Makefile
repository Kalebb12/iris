PY := .venv/bin/python

.PHONY: install up down logs test test-email stop resume

install:
	python3 -m venv .venv && .venv/bin/pip install -q -e '.[dev]'

up:
	docker compose up -d --build
	@echo "Mailpit UI: http://localhost:8025   Agent: http://localhost:8000/health"

down:
	docker compose down

logs:
	docker compose logs -f agent

test:
	$(PY) -m pytest -q

test-email:
	$(PY) scripts/send_test_email.py

stop:
	$(PY) -m iris.cli stop

resume:
	$(PY) -m iris.cli resume
