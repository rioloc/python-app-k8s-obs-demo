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

# Paths excluded from business metrics (they are infrastructure noise).
EXCLUDED_PATHS = {"/healthz", "/readyz", "/metrics"}


def instrument_request(method: str, route: str, status: int, duration: float) -> None:
    """Record one request; route must already be the templated path."""
    if route in EXCLUDED_PATHS:
        return
    REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    LATENCY.labels(method=method, route=route).observe(duration)
