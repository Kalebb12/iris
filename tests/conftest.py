import pytest


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("IRIS_STATE_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("IRIS_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("IRIS_STOP_FILE", str(tmp_path / "STOP"))
    monkeypatch.setenv("IRIS_CLOCK", "sim")
    monkeypatch.setenv("IRIS_SCREENSHOT_DIR", str(tmp_path / "screenshots"))
    # tests must never touch a real stack that happens to be running
    monkeypatch.setenv("MAILPIT_API", "http://127.0.0.1:9")
    monkeypatch.setenv("BANK_URL", "http://127.0.0.1:9")
    return tmp_path
