"""Small FastAPI order service used for the 'Deploy Python App in Kubernetes' demo.

Orders live in PostgreSQL (namespace storage) behind PgBouncer; the app keeps
a small connection pool per Pod and reaches the database at
pgbouncer.storage.svc.cluster.local:6432 (see the Deployment manifest).
"""

import os
import socket

from fastapi import FastAPI, HTTPException, Query
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

APP_VERSION = os.getenv("APP_VERSION", "dev")
HOSTNAME = socket.gethostname()

app = FastAPI(title="Order Service", version=APP_VERSION)

# One connection pool per Pod: min_size connections are kept alive in the
# background and each request checks one out. Connection parameters (PGHOST
# etc.) come from the Deployment manifest, pointing at pgbouncer.
POOL = ConnectionPool(
    min_size=2,
    max_size=4,
    open=True,
    timeout=3,  # max wait for a connection before failing the request
    kwargs={"connect_timeout": 2},
)


def db():
    return POOL.connection()


def _row_to_order(row) -> dict:
    oid, customer, item, quantity = row
    return {"id": f"ord-{oid:06d}", "customer": customer, "item": item, "quantity": quantity}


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
        "endpoints": ["/orders (GET, POST)", "/healthz", "/readyz"],
    }


@app.get("/orders")
def list_orders(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    # Pagination on the DB side: OFFSET/LIMIT over a stable ORDER BY.
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, customer, item, quantity FROM orders ORDER BY id OFFSET %s LIMIT %s",
            (offset, limit),
        )
        return [_row_to_order(r) for r in cur.fetchall()]


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest):
    with db() as conn, conn.cursor() as cur:
        with conn.transaction():
            cur.execute(
                "INSERT INTO orders (customer, item, quantity) VALUES (%s, %s, %s) RETURNING id",
                (order.customer, order.item, order.quantity),
            )
            (oid,) = cur.fetchone()
        return _row_to_order((oid, order.customer, order.item, order.quantity))


# Liveness stays minimal (is the process alive); readiness now also verifies
# the database dependency, so a Pod is only Ready once Postgres answers.
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    try:
        with db() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:
        raise HTTPException(status_code=503, detail="database not ready")
    return {"status": "ok"}
