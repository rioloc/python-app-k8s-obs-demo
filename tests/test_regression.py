"""Branch 03: the intentional order-processing regression, made explicit."""

from fastapi.testclient import TestClient

from app.main import SAMPLE_ORDERS, app

client = TestClient(app)


def _create(customer="zoe", item="widget", quantity=1):
    return client.post(
        "/orders", json={"customer": customer, "item": item, "quantity": quantity}
    )


def test_intentional_regression_fails_every_fourth_order():
    # INTENTIONAL BUG (demo): every 4th sequential order id returns HTTP 500.
    # This test documents the regression; the fix on the rollback (v2) branch
    # is to remove the checksum validation in create_order.
    statuses = [_create().status_code for _ in range(8)]
    assert statuses.count(500) == 2, statuses  # exactly 25% fail, deterministically
    assert statuses.count(201) == 6, statuses


def test_regression_logs_cause(capsys):
    # The 500s must be diagnosable from Loki: structured fields + traceback.
    import json

    for _ in range(4):
        r = _create()
        out = capsys.readouterr().out
        if r.status_code == 500:
            break
    errs = [json.loads(l) for l in out.splitlines() if '"order_processing_failed"' in l]
    assert errs, "expected order_processing_failed log"
    assert errs[0]["level"] == "error"
    assert "Traceback" in errs[0]["exception"]
    assert errs[0]["order_id"].startswith("ord-")


def test_probes_still_pass_with_the_bug():
    # The bug must not fail health checks: Pods stay Running and Ready.
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
