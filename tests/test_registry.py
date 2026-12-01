"""Unit tests for the connection registry (no PostgreSQL needed)."""

import threading
import time

import psycopg
import pytest

from app.registry import ConnectionAcquireTimeout, ConnectionRegistry


class FakeConn:
    def __init__(self):
        self.closed = False
        self.autocommit = False


def make_registry(max_connections=2, acquire_timeout=0.2):
    return ConnectionRegistry(
        max_connections=max_connections,
        acquire_timeout=acquire_timeout,
        create_cooldown=10,
    )


@pytest.fixture(autouse=True)
def fake_connect(monkeypatch):
    # Default: creation succeeds unless a test overrides it.
    monkeypatch.setattr(psycopg, "connect", lambda **kw: FakeConn())


def test_acquires_up_to_capacity_then_times_out(monkeypatch):
    reg = make_registry(max_connections=2)
    created = []
    monkeypatch.setattr(psycopg, "connect", lambda **kw: created.append(FakeConn()) or created[-1])
    a = reg.acquire()
    b = reg.acquire()
    assert a is not b  # exclusive: never the same connection twice
    with pytest.raises(ConnectionAcquireTimeout):
        reg.acquire()  # all busy -> queue -> timeout (503 path)


def test_release_makes_connection_available_again():
    reg = make_registry(max_connections=1)
    a = reg.acquire()
    reg.release(a)
    b = reg.acquire()
    assert b is a  # existing connection is retained and reused
    reg.release(b)


def test_release_happens_on_exception():
    reg = make_registry(max_connections=1)
    conn = reg.acquire()
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        reg.release(conn)  # the _connection() context manager does exactly this
    assert reg.acquire() is conn


def test_creation_failure_falls_back_to_existing(monkeypatch):
    reg = make_registry(max_connections=2)
    first = reg.acquire()  # created, now busy
    reg.release(first)
    # saturate: every further creation attempt is rejected by PostgreSQL
    def rejected(**kw):
        raise psycopg.OperationalError("FATAL: sorry, too many clients already")
    monkeypatch.setattr(psycopg, "connect", rejected)
    conn = reg.acquire()
    assert conn is first  # fallback: reuse the existing available connection
    reg.release(conn)


def test_creation_failure_with_all_busy_queues_then_reuses(monkeypatch):
    reg = make_registry(max_connections=1, acquire_timeout=2)
    first = reg.acquire()  # created, busy
    def rejected(**kw):
        raise psycopg.OperationalError("FATAL: sorry, too many clients already")
    monkeypatch.setattr(psycopg, "connect", rejected)
    result = {}

    def waiter():
        result["conn"] = reg.acquire()

    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.3)
    reg.release(first)  # a connection frees up while the request queues
    t.join(timeout=2)
    assert result["conn"] is first  # queued request got the released connection


def test_creation_cooldown_prevents_retry_storm(monkeypatch):
    reg = make_registry(max_connections=3, acquire_timeout=0.1)
    attempts = []
    def rejected(**kw):
        attempts.append(1)
        raise psycopg.OperationalError("FATAL: sorry, too many clients already")
    monkeypatch.setattr(psycopg, "connect", rejected)
    for _ in range(5):
        with pytest.raises((ConnectionAcquireTimeout, psycopg.OperationalError)):
            reg.acquire()
    assert len(attempts) == 1  # one failure -> cooldown, no hammering


def test_broken_connection_dropped_on_release():
    reg = make_registry(max_connections=1)
    conn = reg.acquire()
    conn.closed = True
    reg.release(conn)
    assert reg._idle == []
