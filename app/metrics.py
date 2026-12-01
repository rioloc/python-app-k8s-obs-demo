"""Prometheus instrumentation for the demo app.

Only bounded labels (method, route template, status) — never order ids,
request ids or raw URLs, to keep metric cardinality under control.
"""

from prometheus_client import Counter, Gauge, Histogram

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

# Database health: open (leaked) connections and connection failures.
DB_CONNECTIONS_OPEN = Gauge(
    "db_connections_open",
    "Database connections currently held open by this process",
)

DB_CONNECTION_ERRORS = Counter(
    "db_connection_errors",
    "Database connection errors",
)

# Registry state: exclusive connections held by this process.
DB_CONNECTIONS_IN_USE = Gauge(
    "db_connections_in_use",
    "Registry connections currently serving a request",
)

DB_CONNECTIONS_AVAILABLE = Gauge(
    "db_connections_available",
    "Registry connections idle and available for reuse",
)

DB_CONNECTION_WAITING = Gauge(
    "db_connection_waiting_requests",
    "Requests currently waiting for a registry connection",
)

DB_CONNECTION_ACQUIRE_DURATION = Histogram(
    "db_connection_acquire_duration_seconds",
    "Time spent acquiring a registry connection (including queueing)",
)

DB_CONNECTION_ACQUIRE_TIMEOUTS = Counter(
    "db_connection_acquire_timeouts",
    "Requests that gave up waiting for a registry connection",
)

# Paths excluded from business metrics (they are infrastructure noise).
EXCLUDED_PATHS = {"/healthz", "/readyz", "/metrics"}


def instrument_request(method: str, route: str, status: int, duration: float) -> None:
    """Record one request; route must already be the templated path."""
    if route in EXCLUDED_PATHS:
        return
    REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    LATENCY.labels(method=method, route=route).observe(duration)
