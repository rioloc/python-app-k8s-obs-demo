"""Small stateless FastAPI order service used for the 'Deploy Python App in Kubernetes' demo."""

import os
import socket
import time
import uuid

from fastapi import FastAPI, Request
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


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest):
    # Intentionally minimal: an in-memory list and a sequential id keep
    # the demo deterministic and readable on a projector.
    order_id = f"ord-{len(SAMPLE_ORDERS) + 1:06d}"
    created = {"id": order_id, **order.model_dump()}
    SAMPLE_ORDERS.append(created)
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
