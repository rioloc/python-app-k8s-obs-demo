"""Tests for branch 02: structured log format and Prometheus exposition."""

import json

from fastapi.testclient import TestClient

from app.main import SAMPLE_ORDERS, app

client = TestClient(app)


def test_requests_logged_as_structured_json(capsys):
    # Branch 03: some POSTs fail with the intentional regression; drive the
    # loop until a 201 so the success-path log fields can be asserted.
    for _ in range(4):
        client.post("/orders", json={"customer": "erin", "item": "hub", "quantity": 2})
        lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
        if any(e.get("event") == "order_created" for e in lines):
            break
    req = [e for e in lines if e.get("event") == "request"][-1]
    assert req["level"] == "info"
    assert "timestamp" in req
    assert req["method"] == "POST" and req["route"] == "/orders"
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
    assert 'route="/orders"' in body
    assert 'status="201"' in body or 'status="500"' in body
    assert "# HELP http_request_duration_seconds" in body


def test_error_path_counted_and_logged(capsys):
    SAMPLE_ORDERS.clear()
    r = client.post("/orders", json={"customer": "x", "item": "y", "quantity": 0})
    assert r.status_code == 422
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
    req = [e for e in lines if e.get("event") == "request"][-1]
    assert req["status"] == 422


def test_health_excluded_from_business_metrics():
    before = client.get("/metrics").text
    client.get("/healthz")
    client.get("/readyz")
    after = client.get("/metrics").text
    assert 'route="/healthz"' not in after
    assert 'route="/readyz"' not in after
