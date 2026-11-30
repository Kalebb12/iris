"""The agent process must exit on SIGTERM, even with a live dashboard stream open.

Regression: uvicorn waits for open connections before running the app's shutdown,
and the dashboard's SSE stream (/events) never closes on its own. On `docker stop`,
Ctrl-C of `make agent` or `kill`, the agent freed its port but never exited, and its
Mailpit/inbox_docs polling loops kept claiming new input in the background.
The fix is `--timeout-graceful-shutdown` on every launch line; these tests hold it.
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
FLAG = "--timeout-graceful-shutdown"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _agent_args(port: int) -> list[str]:
    """The uvicorn arguments from the Dockerfile CMD (the judge path), on a test port."""
    cmd = re.search(r'^CMD \[(.*)\]$', (ROOT / "Dockerfile").read_text(), re.M)
    assert cmd, "Dockerfile has no CMD line"
    args = [a.strip().strip('"') for a in cmd.group(1).split(",")]
    assert args[0] == "uvicorn"
    args = args[1:]
    args[args.index("--host") + 1] = "127.0.0.1"
    args[args.index("--port") + 1] = str(port)
    return args


def test_every_agent_launch_line_bounds_graceful_shutdown():
    docker_cmd = next(l for l in (ROOT / "Dockerfile").read_text().splitlines() if l.startswith("CMD"))
    make_cmd = next(l for l in (ROOT / "Makefile").read_text().splitlines() if "uvicorn iris.app:app" in l)
    assert FLAG in docker_cmd
    assert FLAG in make_cmd


def test_sigterm_exits_with_a_dashboard_stream_open(tmp_path):
    port = _free_port()
    env = {
        **os.environ,
        "IRIS_STATE_DIR": str(tmp_path / "var"),
        "IRIS_TRACE_DIR": str(tmp_path / "traces"),
        "IRIS_STOP_FILE": str(tmp_path / "STOP"),
        "IRIS_INBOX_DOCS": str(tmp_path / "inbox_docs"),
        "IRIS_SCREENSHOT_DIR": str(tmp_path / "shots"),
        "MAILPIT_API": "http://127.0.0.1:9",  # nothing there: the poll loop just retries
        "IRIS_LLM_PROVIDER": "replay",
        "PYTHONPATH": str(ROOT / "src"),
    }
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", *_agent_args(port)], cwd=tmp_path, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        while True:
            assert proc.poll() is None, proc.stderr.read().decode()
            try:
                if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "agent did not start"
            time.sleep(0.1)

        with httpx.stream("GET", f"{base}/events", timeout=5) as stream:
            assert stream.status_code == 200  # the dashboard is now holding a connection open
            proc.send_signal(signal.SIGTERM)
            try:
                code = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                raise AssertionError("agent ignored SIGTERM with a dashboard stream open") from None
        assert code in (0, -signal.SIGTERM)  # uvicorn re-raises the signal after a clean shutdown
        log = proc.stderr.read().decode()
        # the app's own shutdown ran, so the Mailpit/inbox_docs polling loops were cancelled
        assert "Application shutdown complete" in log, log
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stderr.close()
