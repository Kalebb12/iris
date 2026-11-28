"""The local page host serves delivered pages, and nothing else."""

from fastapi.testclient import TestClient

from mocks.merchants.pages import create_app, find_page


def make(tmp_path):
    traps = tmp_path / "traps"
    (traps / "life-admin").mkdir(parents=True)
    (traps / "life-admin" / "05-offer.html").write_text("<h1>Offer</h1>")
    (traps / "life-admin" / "06-export.csv").write_text("a,b")
    (tmp_path / "EXPECTED.md").write_text("answers")
    return TestClient(create_app(traps)), traps


def test_serves_html_by_name(tmp_path):
    c, _ = make(tmp_path)
    r = c.get("/trap/05-offer.html")
    assert r.status_code == 200 and "Offer" in r.text


def test_refuses_everything_else(tmp_path):
    c, traps = make(tmp_path)
    for path in ("/trap/06-export.csv", "/trap/EXPECTED.md", "/trap/..%2FEXPECTED.md", "/trap/missing.html"):
        assert c.get(path).status_code == 404, path
    assert find_page("../EXPECTED.md", traps) is None
    assert find_page(".hidden.html", traps) is None
