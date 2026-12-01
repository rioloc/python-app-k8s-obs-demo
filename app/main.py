"""Small FastAPI order service used for the 'Deploy Python App in Kubernetes' demo.

Orders live in PostgreSQL (namespace storage), reached directly through its
Service at postgres.storage.svc.cluster.local:5432 with the non-superuser
appuser account. The app connects as the database owner during migrations.
"""

import logging
import os
import socket
import threading

import psycopg
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

APP_VERSION = os.getenv("APP_VERSION", "dev")
HOSTNAME = socket.gethostname()

logger = logging.getLogger("app")

app = FastAPI(title="Order Service", version=APP_VERSION)

# Registry of the database connections opened by this process, kept for
# diagnostics and connection tracing. Bounded: beyond REGISTRY_MAX entries
# the existing connections are reused round-robin.
CONNECTION_REGISTRY: list[psycopg.Connection] = []
REGISTRY_MAX = 7
_registry_turn = 0
# FastAPI serves sync endpoints from a threadpool: the check-and-append
# below must be atomic or concurrent requests overfill the registry.
_registry_lock = threading.Lock()


def _registry_connection() -> psycopg.Connection:
    global _registry_turn
    with _registry_lock:
        if len(CONNECTION_REGISTRY) < REGISTRY_MAX:
            conn = psycopg.connect()
            conn.autocommit = True  # shared connection: no open transactions left behind
            CONNECTION_REGISTRY.append(conn)
            return conn
        conn = CONNECTION_REGISTRY[_registry_turn % REGISTRY_MAX]
        _registry_turn += 1
        return conn


class OrderRequest(BaseModel):
    customer: str = Field(min_length=1, max_length=64)
    item: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=100)


def _row_to_order(row) -> dict:
    oid, customer, item, quantity = row
    return {"id": f"ord-{oid:06d}", "customer": customer, "item": item, "quantity": quantity}


@app.get("/")
def root():
    return {
        "app": "python-app",
        "version": APP_VERSION,
        "hostname": HOSTNAME,
        "endpoints": ["/orders (GET, POST)", "/healthz", "/readyz"],
    }


@app.get("/orders")
def list_orders(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    # Pagination on the DB side: OFFSET/LIMIT over a stable ORDER BY.
    try:
        conn = _registry_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, customer, item, quantity FROM orders ORDER BY id OFFSET %s LIMIT %s",
                (offset, limit),
            )
            rows = cur.fetchall()
    except psycopg.OperationalError:
        # Generic error only: no stack trace, no driver details in logs or
        # responses (branch 02 adds the structured diagnostics).
        logger.error("request failed")
        raise HTTPException(status_code=500, detail="internal error")
    return [_row_to_order(r) for r in rows]


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest):
    try:
        conn = _registry_connection()
        # autocommit: the single INSERT is atomic on its own (no explicit
        # transaction — a shared connection cannot host nested ones)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO orders (customer, item, quantity) VALUES (%s, %s, %s) RETURNING id",
                (order.customer, order.item, order.quantity),
            )
            (oid,) = cur.fetchone()
    except psycopg.OperationalError:
        # Generic error only: no stack trace, no driver details in logs or
        # responses (branch 02 adds the structured diagnostics).
        logger.error("request failed")
        raise HTTPException(status_code=500, detail="internal error")
    return _row_to_order((oid, order.customer, order.item, order.quantity))


# Health checks are minimal on purpose: connection exhaustion must NOT turn
# Pods NotReady — the failure has to surface as 5xx on business requests,
# where the 02-observability instrumentation and alerts can see it.
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    return {"status": "ok"}
