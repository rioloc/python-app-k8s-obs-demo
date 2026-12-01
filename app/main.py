"""Small FastAPI order service used for the 'Deploy Python App in Kubernetes' demo.

Orders live in PostgreSQL (namespace storage), reached directly through its
Service at postgres.storage.svc.cluster.local:5432 with the non-superuser
appuser account (see the Deployment manifest).
"""

import os
import socket
import time
import uuid

import psycopg
from fastapi import FastAPI, HTTPException, Query, Request
from prometheus_client import make_asgi_app
from pydantic import BaseModel, Field

from app.logging_config import configure_logging, get_logger
from app.metrics import (
    DB_CONNECTION_ERRORS,
    DB_CONNECTIONS_OPEN,
    ORDERS_CREATED,
    instrument_request,
)

# With context managers no connection outlives a request: this stays at 0.
DB_CONNECTIONS_OPEN.set(0)

APP_VERSION = os.getenv("APP_VERSION", "dev")
HOSTNAME = socket.gethostname()

configure_logging()
logger = get_logger("app")

app = FastAPI(title="Order Service", version=APP_VERSION)



def _row_to_order(row) -> dict:
    oid, customer, item, quantity = row
    return {"id": f"ord-{oid:06d}", "customer": customer, "item": item, "quantity": quantity}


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
def list_orders(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    # FIX (03-fix): a context manager now closes the connection on every
    # exit path, so GET /orders no longer leaks (the db_connections_open
    # gauge stays at zero and connection errors disappear).
    try:
        with psycopg.connect(connect_timeout=2) as conn, conn.cursor() as cur:
            # Pagination on the DB side: OFFSET/LIMIT over a stable ORDER BY.
            cur.execute(
                "SELECT id, customer, item, quantity FROM orders ORDER BY id OFFSET %s LIMIT %s",
                (offset, limit),
            )
            rows = cur.fetchall()
    except psycopg.OperationalError as exc:
        # Transient database errors are still logged and counted.
        DB_CONNECTION_ERRORS.inc()
        logger.error("database_connection_error", error=str(exc)[:200])
        raise HTTPException(status_code=500, detail="database connection error")
    return [_row_to_order(r) for r in rows]


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest):
    # Correct usage for contrast: a context manager closes the connection.
    with psycopg.connect(connect_timeout=2) as conn, conn.cursor() as cur:
        with conn.transaction():
            cur.execute(
                "INSERT INTO orders (customer, item, quantity) VALUES (%s, %s, %s) RETURNING id",
                (order.customer, order.item, order.quantity),
            )
            (oid,) = cur.fetchone()
    logger.info("order_created", order_id=f"ord-{oid:06d}", customer=order.customer, item=order.item)
    ORDERS_CREATED.inc()
    return _row_to_order((oid, order.customer, order.item, order.quantity))


# Health checks are minimal on purpose: a saturated PgBouncer pool must NOT
# turn Pods NotReady — the failure has to surface as 5xx on business requests,
# where the instrumentation and the PythonAppHighErrorRate alert can see it.
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    return {"status": "ok"}
