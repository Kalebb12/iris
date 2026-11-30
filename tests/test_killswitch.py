import asyncio
import time

import pytest

from iris.killswitch import KillSwitch, Stopped


def test_engage_and_reset(tmp_path):
    ks = KillSwitch(tmp_path / "STOP")
    assert not ks.engaged()
    ks.engage("judge pressed stop")
    assert ks.engaged() and "judge pressed stop" in ks.reason()
    with pytest.raises(Stopped):
        ks.check()
    ks.reset()
    assert not ks.engaged() and not (tmp_path / "STOP").exists()


def test_stop_file_created_by_hand_is_honoured(tmp_path):
    ks = KillSwitch(tmp_path / "STOP")
    (tmp_path / "STOP").touch()
    assert ks.engaged()


def test_stop_survives_a_restart(tmp_path):
    KillSwitch(tmp_path / "STOP").engage("before crash")
    assert KillSwitch(tmp_path / "STOP").engaged()


async def test_pending_tool_call_is_cancelled_mid_run(tmp_path):
    ks = KillSwitch(tmp_path / "STOP")
    side_effect = []

    async def slow_click():
        await asyncio.sleep(5)
        side_effect.append("clicked")  # must never happen

    async def press_stop_soon():
        await asyncio.sleep(0.15)
        ks.engage("mid-run stop")

    start = time.monotonic()
    stopper = asyncio.create_task(press_stop_soon())
    with pytest.raises(Stopped, match="mid-run stop"):
        await ks.guard(slow_click(), poll=0.05)
    await stopper
    assert time.monotonic() - start < 1.0
    await asyncio.sleep(0.05)
    assert side_effect == []


async def test_guard_refuses_to_start_when_engaged(tmp_path):
    ks = KillSwitch(tmp_path / "STOP")
    ks.engage()
    started = []

    async def act():
        started.append(True)

    with pytest.raises(Stopped):
        await ks.guard(act())
    await asyncio.sleep(0)
    assert started == []


async def test_guard_returns_result_when_not_stopped(tmp_path):
    async def ok():
        return 42

    assert await KillSwitch(tmp_path / "STOP").guard(ok()) == 42


def test_resume_from_another_process_releases_this_one(tmp_path):
    agent, cli = KillSwitch(tmp_path / "STOP"), KillSwitch(tmp_path / "STOP")
    agent.engage("dashboard stop")
    assert cli.engaged()
    cli.reset()  # `iris resume`
    assert not agent.engaged()


def test_unwritable_stop_file_still_stops_in_process(tmp_path):
    ks = KillSwitch(tmp_path / "no-such-dir" / "file-not-dir" / "STOP")
    (tmp_path / "no-such-dir").write_text("a file where a dir should be")
    ks.engage("x")
    assert ks.engaged()


def test_default_stop_file_is_in_the_shared_state_dir(monkeypatch, tmp_path):
    """The host CLI and the docker agent share only var/, so the default STOP file must live there."""
    monkeypatch.delenv("IRIS_STOP_FILE", raising=False)
    monkeypatch.setenv("IRIS_STATE_DIR", str(tmp_path / "var"))
    agent, cli = KillSwitch(), KillSwitch()
    assert agent.stop_file == tmp_path / "var" / "STOP"
    cli.engage("make stop")
    assert agent.engaged()
