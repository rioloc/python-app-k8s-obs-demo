"""Tests: structured log format, Prometheus exposition and the leak behavior.

Requires PostgreSQL (make test starts a disposable container).
"""

import json

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_requests_logged_as_structured_json(capsys):
    client.post("/orders", json={"customer": "erin", "item": "hub", "quantity": 2})
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
    assert lines, "expected at least one JSON log line on stdout"
    req = [e for e in lines if e.get("event") == "request"][-1]
    assert req["level"] == "info"
    assert "timestamp" in req
    assert req["method"] == "POST" and req["route"] == "/orders" and req["status"] == 201
    assert req["hostname"]
    assert "duration_ms" in req
    order = [e for e in lines if e.get("event") == "order_created"][-1]
    assert order["order_id"].startswith("ord-")
    assert order["customer"] == "erin"


def test_metrics_endpoint_exposition():
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]
    body = r.text
    assert "# HELP http_requests_total" in body
    assert 'route="/orders"' in body and 'status="201"' in body
    assert "# HELP http_request_duration_seconds" in body


def test_error_path_counted_and_logged(capsys):
    r = client.post("/orders", json={"customer": "x", "item": "y", "quantity": 0})
    assert r.status_code == 422
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
    req = [e for e in lines if e.get("event") == "request"][-1]
    assert req["status"] == 422


def test_orders_created_metric():
    before = client.get("/metrics").text
    total_before = [l for l in before.splitlines() if l.startswith("orders_created_total")]
    client.post("/orders", json={"customer": "finn", "item": "cable", "quantity": 1})
    after = client.get("/metrics").text
    total_after = [l for l in after.splitlines() if l.startswith("orders_created_total")]
    assert total_after, "expected orders_created_total in exposition"
    if total_before:
        assert float(total_after[0].split()[1]) > float(total_before[0].split()[1])


def test_health_excluded_from_business_metrics():
    client.get("/healthz")
    client.get("/readyz")
    body = client.get("/metrics").text
    assert 'route="/healthz"' not in body
    assert 'route="/readyz"' not in body


def test_get_orders_closes_its_connection():
    # The fix: every GET /orders opens a connection via a psycopg context
    # manager, which closes it immediately after the request.
    import app.main as m

    orig_connect = m.psycopg.connect
    opened = []

    def tracking_connect(*a, **kw):
        conn = orig_connect(*a, **kw)
        opened.append(conn)
        return conn

    m.psycopg.connect = tracking_connect
    try:
        r = client.get("/orders")
    finally:
        m.psycopg.connect = orig_connect
    assert r.status_code == 200
    assert len(opened) == 1
    assert opened[0].closed
