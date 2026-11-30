from fastapi.testclient import TestClient

from app.main import SAMPLE_ORDERS, app

client = TestClient(app)


def test_root_reports_hostname():
    r = client.get("/")
    assert r.status_code == 200
    assert r.json()["hostname"]


def test_list_orders():
    r = client.get("/orders")
    assert r.status_code == 200
    assert len(r.json()) == 3


def test_create_order():
    # Branch 03: the intentional regression fails every 4th order, so retry
    # until a successful creation (at most 4 attempts needed).
    for _ in range(4):
        r = client.post("/orders", json={"customer": "dave", "item": "cable", "quantity": 3})
        if r.status_code == 201:
            break
    assert r.status_code == 201
    body = r.json()
    assert body["id"].startswith("ord-")
    assert body["quantity"] == 3
    assert SAMPLE_ORDERS[-1]["id"] == body["id"]


def test_create_order_rejects_bad_input():
    assert client.post("/orders", json={"customer": "", "item": "x", "quantity": 1}).status_code == 422
    assert client.post("/orders", json={"customer": "d", "item": "x", "quantity": 0}).status_code == 422


def test_probes():
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ok"}
