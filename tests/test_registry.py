from iris import registry


def test_lookup_by_name_and_alias():
    assert registry.by_name("StreamCo").id == "streamco"
    assert registry.by_name("  stream co ").id == "streamco"
    assert registry.by_name("STREAMCO Premium").id == "streamco"
    assert registry.by_name("StreamCorp") is None
    assert registry.by_name(None) is None


def test_lookup_by_sender_domain_is_exact():
    assert registry.by_sender_domain("streamco.mock.local").id == "streamco"
    assert registry.by_sender_domain("streamco.mock.local.evil.test") is None


def test_base_url_from_env(monkeypatch):
    m = registry.MERCHANTS["streamco"]
    assert m.base_url == "http://localhost:8101"
    monkeypatch.setenv("STREAMCO_URL", "http://merchants:8101/")
    assert m.base_url == "http://merchants:8101"
    assert m.browse_hosts == {"merchants:8101"}


def test_callnow_is_phone_only():
    assert registry.MERCHANTS["callnow"].cancel_channel == "phone"
