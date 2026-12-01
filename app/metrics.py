"""Prometheus instrumentation for the demo app.

Only bounded labels (method, route template, status) — never order ids,
request ids or raw URLs, to keep metric cardinality under control.
"""

from prometheus_client import Counter, Histogram

REQUESTS = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "route", "status"],
)

LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "route"],
)

# Applicative metric: number of orders successfully created.
ORDERS_CREATED = Counter(
    "orders_created",
    "Orders successfully created",
)

# Database health: connections opened by this process and connection failures.
# Note: these are process-side counters; actual PostgreSQL sessions and
# capacity are monitored via the postgres-exporter, never via these.
DB_CONNECTIONS_CREATED = Counter(
    "db_connections_created",
    "Database connections opened by this process",
)

DB_CONNECTION_ERRORS = Counter(
    "db_connection_errors",
    "Database connection errors",
)

# Paths excluded from business metrics (they are infrastructure noise).
EXCLUDED_PATHS = {"/healthz", "/readyz", "/metrics"}


def instrument_request(method: str, route: str, status: int, duration: float) -> None:
    """Record one request; route must already be the templated path."""
    if route in EXCLUDED_PATHS:
        return
    REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    LATENCY.labels(method=method, route=route).observe(duration)
