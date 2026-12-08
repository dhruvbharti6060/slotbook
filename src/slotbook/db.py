"""SQLite storage."""

from __future__ import annotations

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS templates (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    zone      TEXT    NOT NULL,
    weekday   INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start     TEXT    NOT NULL,
    "end"     TEXT    NOT NULL,
    capacity  INTEGER NOT NULL CHECK (capacity > 0),
    active    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_templates_zone ON templates(zone, weekday);

CREATE TABLE IF NOT EXISTS blackouts (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    date   TEXT NOT NULL,
    zone   TEXT,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_blackouts_date ON blackouts(date);

CREATE TABLE IF NOT EXISTS bookings (
    id            TEXT PRIMARY KEY,
    template_id   INTEGER NOT NULL REFERENCES templates(id),
    date          TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    phone         TEXT NOT NULL DEFAULT '',
    address       TEXT NOT NULL DEFAULT '',
    order_ref     TEXT,
    status        TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    created_at    TEXT NOT NULL,
    cancelled_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookings_slot ON bookings(template_id, date, status);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bookings_order_ref
    ON bookings(order_ref) WHERE order_ref IS NOT NULL AND status = 'booked';
"""


def connect(path: str) -> sqlite3.Connection:
    """Open a connection in autocommit mode; callers manage transactions explicitly."""
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_db(path: str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()
