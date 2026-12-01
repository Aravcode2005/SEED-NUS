"""SQLite persistence layer for IF/GO.

Every table the agent touches lives here. Booking tools always read rows back
from this database before reporting success, so the DB is the single source
of truth.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Simulated travel providers (flights, trains, hotels).
CREATE TABLE IF NOT EXISTS inventory (
    id             TEXT PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('flight','train','hotel')),
    provider       TEXT NOT NULL,
    origin         TEXT,               -- NULL for hotels
    destination    TEXT NOT NULL,      -- city of the hotel for hotels
    depart_date    TEXT NOT NULL,      -- check-in date for hotels
    arrive_date    TEXT NOT NULL,      -- check-out date for hotels
    price          REAL NOT NULL,
    seats          INTEGER NOT NULL,
    refundable     INTEGER NOT NULL,   -- 1 = refundable fare
    cancel_fee_pct REAL NOT NULL,      -- % of price kept on cancellation
    price_trend    REAL NOT NULL DEFAULT 0  -- expected % rise if we wait
);

-- External events a trip can depend on ("selected for hackathon").
CREATE TABLE IF NOT EXISTS events (
    key         TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','rejected')),
    likelihood  REAL NOT NULL DEFAULT 0.5,  -- traveller's estimate, 0..1
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A travel intention: a trip that may or may not happen.
CREATE TABLE IF NOT EXISTS trips (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    origin       TEXT NOT NULL,
    destination  TEXT NOT NULL,
    start_date   TEXT NOT NULL,
    end_date     TEXT NOT NULL,
    budget_cap   REAL NOT NULL,
    priority     INTEGER NOT NULL CHECK (priority BETWEEN 1 AND 5),
    condition_event TEXT REFERENCES events(key),  -- NULL = unconditional
    needs_hotel  INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL DEFAULT 'waiting'
                 CHECK (status IN ('waiting','eligible','booked','cancelled','dropped')),
    notes        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS bookings (
    id           TEXT PRIMARY KEY,
    trip_id      TEXT NOT NULL REFERENCES trips(id),
    inventory_id TEXT NOT NULL REFERENCES inventory(id),
    price_paid   REAL NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('confirmed','cancelled','replaced')),
    refund       REAL NOT NULL DEFAULT 0,
    fee          REAL NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Append-only financial ledger. amount > 0 = money out, < 0 = money back.
CREATE TABLE IF NOT EXISTS ledger (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL DEFAULT (datetime('now')),
    trip_id    TEXT,
    booking_id TEXT,
    entry_type TEXT NOT NULL CHECK (entry_type IN ('charge','refund','fee')),
    amount     REAL NOT NULL,
    note       TEXT NOT NULL
);

-- Pending approvals for money-moving actions.
CREATE TABLE IF NOT EXISTS authorizations (
    token      TEXT PRIMARY KEY,
    action     TEXT NOT NULL,
    payload    TEXT NOT NULL,  -- JSON
    summary    TEXT NOT NULL,
    amount     REAL NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending','approved','rejected','expired')),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Human-readable decision log ("why did the agent do that?").
CREATE TABLE IF NOT EXISTS decisions (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL DEFAULT (datetime('now')),
    trip_id TEXT,
    verdict TEXT NOT NULL,
    reasons TEXT NOT NULL  -- JSON list of strings
);
"""


def default_db_path() -> Path:
    return Path(os.environ.get("IFGO_DB", Path(__file__).resolve().parent.parent / "ifgo.db"))


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or default_db_path()), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def row(cur) -> dict | None:
    r = cur.fetchone()
    return dict(r) if r else None
