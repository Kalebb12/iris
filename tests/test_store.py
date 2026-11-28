import threading

from iris.store import Store


def test_claim_is_exactly_once_under_races(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    wins = []
    threads = [threading.Thread(target=lambda i=i: wins.append(s.claim_message("m1", f"r{i}"))) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert wins.count(True) == 1


def test_status_release_and_known(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    s.claim_message("a", "r1")
    s.set_message_status("a", "DETECTED")
    assert s.message("a")["status"] == "DETECTED"
    assert s.known_messages(["a", "b"]) == {"a"} and s.known_messages([]) == set()
    s.release_message("a")
    assert s.message("a") is None and s.claim_message("a", "r2")
