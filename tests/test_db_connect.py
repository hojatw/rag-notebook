"""`connect()` on a database that several openers create at the same moment."""
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import app.db as db


def _use_database(monkeypatch, directory):
    monkeypatch.setattr(db, "DATA_DIR", directory)
    monkeypatch.setattr(db, "UPLOAD_DIR", directory / "uploads")
    monkeypatch.setattr(db, "DB_PATH", directory / "app.sqlite3")


def test_simultaneous_first_connections_all_succeed(monkeypatch, tmp_path):
    """SQLite refuses a contended switch to WAL at once, whatever busy_timeout says.

    Only the first connections to a new file make that switch, so each round
    uses a new one. Several rounds, because a single one can miss the race.
    """
    openers = 6
    with ThreadPoolExecutor(openers) as pool:
        for round_number in range(30):
            _use_database(monkeypatch, tmp_path / str(round_number))
            barrier = threading.Barrier(openers)

            def open_once():
                barrier.wait()
                conn = db.connect()
                try:
                    return conn.execute("PRAGMA journal_mode").fetchone()[0]
                finally:
                    conn.close()

            modes = [future.result() for future in [pool.submit(open_once) for _ in range(openers)]]
            assert modes == ["wal"] * openers


class _StubConnection:
    def __init__(self, error):
        self.error, self.calls = error, 0

    def execute(self, sql):
        self.calls += 1
        raise self.error


def _operational_error(code):
    error = sqlite3.OperationalError("stub")
    error.sqlite_errorcode = code
    return error


def test_wal_retry_gives_up_after_the_time_limit(monkeypatch):
    monkeypatch.setattr(db, "BUSY_TIMEOUT_MS", 100)
    conn = _StubConnection(_operational_error(sqlite3.SQLITE_BUSY))
    started = time.monotonic()
    with pytest.raises(sqlite3.OperationalError):
        db._enable_wal(conn)
    assert 0.1 <= time.monotonic() - started < 5
    assert conn.calls > 1


def test_wal_errors_other_than_a_lock_are_not_retried():
    conn = _StubConnection(_operational_error(sqlite3.SQLITE_READONLY))
    with pytest.raises(sqlite3.OperationalError):
        db._enable_wal(conn)
    assert conn.calls == 1
