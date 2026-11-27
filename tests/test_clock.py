from datetime import datetime, timedelta, timezone

import pytest

from iris.clock import RealClock, SimClock, get_clock, parse_duration


def test_sim_clock_advance_is_visible_to_a_second_instance(tmp_path):
    a, b = SimClock(tmp_path / "c.json"), SimClock(tmp_path / "c.json")
    before = b.now()
    a.advance(timedelta(days=8))
    assert b.now() - before >= timedelta(days=8)


def test_sim_clock_never_goes_backwards(tmp_path):
    with pytest.raises(ValueError):
        SimClock(tmp_path / "c.json").advance(timedelta(seconds=-1))


def test_sim_clock_set_and_reset(tmp_path):
    c = SimClock(tmp_path / "c.json")
    target = datetime(2030, 1, 1, tzinfo=timezone.utc)
    assert abs(c.set(target) - target) < timedelta(seconds=1)
    c.reset()
    assert abs(c.now() - datetime.now(timezone.utc)) < timedelta(seconds=1)


def test_corrupt_state_file_falls_back_to_zero_offset(tmp_path):
    f = tmp_path / "c.json"
    f.write_text("{not json")
    assert abs(SimClock(f).offset) == timedelta(0)


def test_parse_duration():
    assert parse_duration("8d") == timedelta(days=8)
    assert parse_duration("1d12h") == timedelta(days=1, hours=12)
    assert parse_duration("90m") == timedelta(minutes=90)
    for bad in ["", "8", "8x", "tomorrow", "8d junk"]:
        with pytest.raises(ValueError):
            parse_duration(bad)


def test_get_clock_modes(monkeypatch):
    monkeypatch.setenv("IRIS_CLOCK", "real")
    assert isinstance(get_clock(), RealClock)
    monkeypatch.setenv("IRIS_CLOCK", "sim")
    assert isinstance(get_clock(), SimClock)
    monkeypatch.setenv("IRIS_CLOCK", "fast")
    with pytest.raises(ValueError):
        get_clock()
