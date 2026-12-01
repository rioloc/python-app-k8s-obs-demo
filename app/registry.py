"""Thread-safe database connection registry.

Each process keeps up to `max_connections` PostgreSQL connections. A request
acquires one connection exclusively; concurrent requests never share it.
When the registry is below capacity a new connection is created lazily. If
PostgreSQL rejects the connection (exhaustion), the request falls back to an
existing available connection, or queues until one is released. Requests
that wait longer than `acquire_timeout` fail with 503 (see main.py). After a
rejected creation no new connection is attempted for `create_cooldown`
seconds, so a saturated PostgreSQL is not hammered with retries.
"""

import os
import threading
import time

import psycopg

from app.logging_config import get_logger
from app.metrics import (
    DB_CONNECTION_ERRORS,
    DB_CONNECTIONS_AVAILABLE,
    DB_CONNECTIONS_IN_USE,
    DB_CONNECTIONS_OPEN,
    DB_CONNECTION_ACQUIRE_DURATION,
    DB_CONNECTION_ACQUIRE_TIMEOUTS,
    DB_CONNECTION_WAITING,
)

logger = get_logger("app.registry")


class ConnectionAcquireTimeout(Exception):
    """No connection became available within the acquire timeout."""


class ConnectionRegistry:
    def __init__(
        self,
        max_connections: int,
        acquire_timeout: float,
        create_cooldown: float,
    ):
        self._max = max_connections
        self._acquire_timeout = acquire_timeout
        self._create_cooldown = create_cooldown
        self._cond = threading.Condition()
        self._idle: list[psycopg.Connection] = []
        self._busy: set[int] = set()  # id() of connections currently in use
        self._no_create_until = 0.0

    def _gauges(self) -> None:
        DB_CONNECTIONS_OPEN.set(len(self._idle) + len(self._busy))
        DB_CONNECTIONS_IN_USE.set(len(self._busy))
        DB_CONNECTIONS_AVAILABLE.set(len(self._idle))

    def acquire(self) -> psycopg.Connection:
        deadline = time.monotonic() + self._acquire_timeout
        start = time.monotonic()
        with self._cond:
            DB_CONNECTION_WAITING.inc()
            try:
                while True:
                    # Below capacity: create a new connection lazily.
                    if (
                        len(self._idle) + len(self._busy) < self._max
                        and time.monotonic() >= self._no_create_until
                    ):
                        # shortcut: created under the lock; a hanging connect
                        # (connect_timeout=2) can block releases briefly —
                        # acceptable here, saturating PG fails fast
                        try:
                            conn = psycopg.connect(connect_timeout=2)
                            conn.autocommit = True
                        except psycopg.OperationalError as exc:
                            DB_CONNECTION_ERRORS.inc()
                            logger.error("database_connection_error", error=str(exc)[:200])
                            self._no_create_until = time.monotonic() + self._create_cooldown
                            if self._idle or self._busy:
                                # Fallback: reuse existing connections; if all
                                # are busy the request queues below.
                                logger.warning(
                                    "connection_fallback",
                                    idle=len(self._idle),
                                    busy=len(self._busy),
                                    reason="connection creation rejected",
                                )
                            else:
                                raise  # no connection to fall back to
                        else:
                            self._busy.add(id(conn))
                            self._gauges()
                            DB_CONNECTION_ACQUIRE_DURATION.observe(time.monotonic() - start)
                            return conn
                    if self._idle:
                        conn = self._idle.pop(0)
                        self._busy.add(id(conn))
                        self._gauges()
                        DB_CONNECTION_ACQUIRE_DURATION.observe(time.monotonic() - start)
                        return conn
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        DB_CONNECTION_ACQUIRE_TIMEOUTS.inc()
                        logger.warning(
                            "connection_acquire_timeout",
                            timeout_s=self._acquire_timeout,
                            open=len(self._idle) + len(self._busy),
                        )
                        raise ConnectionAcquireTimeout()
                    self._cond.wait(remaining)
            finally:
                DB_CONNECTION_WAITING.dec()

    def release(self, conn: psycopg.Connection) -> None:
        with self._cond:
            self._busy.discard(id(conn))
            if conn.closed:
                # Broken connections are not retained.
                self._idle = [c for c in self._idle if c is not conn]
            else:
                self._idle.append(conn)
            self._gauges()
            self._cond.notify()


registry = ConnectionRegistry(
    max_connections=int(os.getenv("DB_REGISTRY_MAX", "7")),
    acquire_timeout=float(os.getenv("DB_ACQUIRE_TIMEOUT", "1")),
    create_cooldown=float(os.getenv("DB_CREATE_COOLDOWN", "10")),
)
