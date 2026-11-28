from fastapi.testclient import TestClient

from mocks.bank.app import create_app


def test_post_and_list_charges(tmp_path):
    c = TestClient(create_app(tmp_path / "bank.sqlite"))
    assert c.get("/charges").json() == []
    r = c.post("/charges", json={"merchant": "StreamCo", "amount": 9.99, "description": "x"})
    assert r.status_code == 201 and r.json()["card_last4"] == "4821"
    c.post("/charges", json={"merchant": "Other", "amount": 1})
    assert [x["merchant"] for x in c.get("/charges", params={"merchant": "StreamCo"}).json()] == ["StreamCo"]


def test_ledger_survives_restart(tmp_path):
    TestClient(create_app(tmp_path / "b.sqlite")).post("/charges", json={"merchant": "M", "amount": 2})
    assert len(TestClient(create_app(tmp_path / "b.sqlite")).get("/charges").json()) == 1


def test_rejects_non_positive_amount(tmp_path):
    c = TestClient(create_app(tmp_path / "b.sqlite"))
    assert c.post("/charges", json={"merchant": "M", "amount": 0}).status_code == 422
