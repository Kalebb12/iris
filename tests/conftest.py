import pytest


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("IRIS_STATE_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("IRIS_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("IRIS_STOP_FILE", str(tmp_path / "STOP"))
    monkeypatch.setenv("IRIS_CLOCK", "sim")
    return tmp_path
