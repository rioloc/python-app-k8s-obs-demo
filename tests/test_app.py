"""Tests for the order service. Requires PostgreSQL:

    make test

starts a disposable container (port 55432), applies migrations and runs
pytest with the matching PG* environment.
"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_reports_hostname():
    r = client.get("/")
    assert r.status_code == 200
    assert r.json()["hostname"]


def test_list_orders_defaults():
    r = client.get("/orders")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 20  # default limit
    assert body[0]["id"] == "ord-000001"  # stable ORDER BY id


def test_pagination():
    page1 = client.get("/orders", params={"limit": 10, "offset": 0}).json()
    page2 = client.get("/orders", params={"limit": 10, "offset": 10}).json()
    assert len(page1) == len(page2) == 10
    assert {o["id"] for o in page1}.isdisjoint({o["id"] for o in page2})
    assert page2[0]["id"] == "ord-000011"


def test_pagination_validation():
    assert client.get("/orders", params={"limit": 0}).status_code == 422
    assert client.get("/orders", params={"limit": 101}).status_code == 422
    assert client.get("/orders", params={"offset": -1}).status_code == 422


def test_create_order():
    r = client.post("/orders", json={"customer": "dave", "item": "cable", "quantity": 3})
    assert r.status_code == 201
    body = r.json()
    assert body["id"].startswith("ord-")
    assert body["quantity"] == 3
    # visible on the last page
    last = client.get("/orders", params={"limit": 100, "offset": 0}).json()[-1]
    assert last["id"] == body["id"]


def test_create_order_rejects_bad_input():
    assert client.post("/orders", json={"customer": "", "item": "x", "quantity": 1}).status_code == 422
    assert client.post("/orders", json={"customer": "d", "item": "x", "quantity": 0}).status_code == 422


def test_probes():
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200
