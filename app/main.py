"""Small stateless FastAPI order service used for the 'Deploy Python App in Kubernetes' demo."""

import os
import socket
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from prometheus_client import make_asgi_app
from pydantic import BaseModel, Field

from app.logging_config import configure_logging, get_logger
from app.metrics import instrument_request

APP_VERSION = os.getenv("APP_VERSION", "dev")
HOSTNAME = socket.gethostname()

configure_logging()
logger = get_logger("app")

app = FastAPI(title="Order Service", version=APP_VERSION)


@app.middleware("http")
async def observe(request: Request, call_next):
    request_id = uuid.uuid4().hex[:12]
    start = time.perf_counter()
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception:
        # Unhandled errors are counted as 500 so dashboards never under-report.
        status = 500
        raise
    finally:
        duration = time.perf_counter() - start
        route = request.url.path  # static templates only: bounded label
        instrument_request(request.method, route, status, duration)
        logger.info(
            "request",
            request_id=request_id,
            method=request.method,
            route=route,
            status=status,
            duration_ms=round(duration * 1000, 1),
        )
    return response


# Prometheus /metrics endpoint (correct content type handled by the client).
app.mount("/metrics", make_asgi_app())

# Deterministic sample data: no database, no credentials, no network calls.
SAMPLE_ORDERS = [
    {"id": "ord-000001", "customer": "alice", "item": "keyboard", "quantity": 1},
    {"id": "ord-000002", "customer": "bob", "item": "mouse", "quantity": 2},
    {"id": "ord-000003", "customer": "carol", "item": "monitor", "quantity": 1},
]


class OrderRequest(BaseModel):
    customer: str = Field(min_length=1, max_length=64)
    item: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=100)


@app.get("/")
def root():
    return {
        "app": "python-app",
        "version": APP_VERSION,
        "hostname": HOSTNAME,
        "endpoints": ["/orders (GET, POST)", "/healthz", "/readyz", "/metrics"],
    }


@app.get("/orders")
def list_orders():
    return SAMPLE_ORDERS


# INTENTIONAL REGRESSION (demo bug, branch 03 only): ids come from a
# monotonic counter, so the failure pattern is stable regardless of which
# orders succeed.
_order_seq = 3


def _next_order_id() -> str:
    global _order_seq
    _order_seq += 1
    return f"ord-{_order_seq:06d}"


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest):
    # Intentionally minimal: an in-memory list and a sequential id keep
    # the demo deterministic and readable on a projector.
    order_id = _next_order_id()
    try:
        # INTENTIONAL REGRESSION (demo bug): the new "checksum validation"
        # rejects every 4th order id (~25% of requests, deterministically).
        # It is based on the order id, not on random input, so the traffic
        # generator reliably triggers it. Health checks still pass because
        # only this code path is affected.
        if _order_seq % 4 == 0:
            raise ValueError("order checksum validation failed")
            raise ValueError("order checksum validation failed")
        created = {"id": order_id, **order.model_dump()}
        SAMPLE_ORDERS.append(created)
    except ValueError:
        # Structured context makes the cause findable in Loki.
        logger.exception("order_processing_failed", order_id=order_id, customer=order.customer)
        raise HTTPException(status_code=500, detail="internal error processing order")
    logger.info("order_created", order_id=order_id, customer=order.customer, item=order.item)
    return created


# Health checks are minimal on purpose: the app is stateless, so there is
# nothing deeper to check. Real apps should verify their dependencies here.
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    return {"status": "ok"}
