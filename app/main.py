"""Small stateless FastAPI order service used for the 'Deploy Python App in Kubernetes' demo."""

import os
import socket

from fastapi import FastAPI
from pydantic import BaseModel, Field

APP_VERSION = os.getenv("APP_VERSION", "dev")
HOSTNAME = socket.gethostname()

app = FastAPI(title="Order Service", version=APP_VERSION)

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
        "endpoints": ["/orders (GET, POST)", "/healthz", "/readyz"],
    }


@app.get("/orders")
def list_orders():
    return SAMPLE_ORDERS


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest):
    # Intentionally minimal: an in-memory list and a sequential id keep the
    # demo deterministic and readable on a projector.
    created = {"id": f"ord-{len(SAMPLE_ORDERS) + 1:06d}", **order.model_dump()}
    SAMPLE_ORDERS.append(created)
    return created


# Health checks are minimal on purpose: the app is stateless, so there is
# nothing deeper to check. Real apps should verify their dependencies here.
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    return {"status": "ok"}
