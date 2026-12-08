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

-- Simulated travel market (flights, trains, hotels/stays, activities).
CREATE TABLE IF NOT EXISTS inventory (
    id             TEXT PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('flight','train','hotel','activity')),
    provider       TEXT NOT NULL,
    origin         TEXT,               -- NULL for hotels
    destination    TEXT NOT NULL,      -- city of the hotel for hotels
    depart_date    TEXT NOT NULL,      -- check-in date for hotels
    arrive_date    TEXT NOT NULL,      -- check-out date for hotels
    price          REAL NOT NULL,
    seats          INTEGER NOT NULL,
    refundable     INTEGER NOT NULL,   -- 1 = refundable fare
    cancel_fee_pct REAL NOT NULL,      -- % of price kept on cancellation
    price_trend    REAL NOT NULL DEFAULT 0,  -- expected % rise if we wait
    details        TEXT NOT NULL DEFAULT '{}' -- JSON: departure time, rating, category...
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
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    preferences  TEXT NOT NULL DEFAULT '{}'  -- JSON, see engine.set_preferences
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
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    slot         TEXT  -- outbound / return / stay / activity:<id>, fixed at booking time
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

-- Every MCP tool call the assistant made, so what the AI did can be replayed.
-- Kept across reset_demo_data: the audit trail outlives the demo data it describes.
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL DEFAULT (datetime('now')),
    tool        TEXT NOT NULL,
    args        TEXT NOT NULL,     -- JSON, the tool's arguments by name
    ok          INTEGER NOT NULL,  -- 0 when the call returned {"error": ...}
    result      TEXT NOT NULL,     -- JSON, cut to the first 4000 characters
    duration_ms REAL NOT NULL
);

-- Every confirmation email IF/GO composed: sent, simulated (no mail server) or failed.
CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL DEFAULT (datetime('now')),
    trip_id    TEXT,
    recipients TEXT NOT NULL,  -- JSON list of addresses
    subject    TEXT NOT NULL,
    body       TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('sent','simulated','failed')),
    detail     TEXT NOT NULL DEFAULT ''
);
"""


def default_db_path() -> Path:
    return Path(os.environ.get("IFGO_DB", Path(__file__).resolve().parent.parent / "ifgo.db"))


INVENTORY_COLUMNS = ("id, kind, provider, origin, destination, depart_date, arrive_date, price, seats, "
                     "refundable, cancel_fee_pct, price_trend")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn: sqlite3.Connection) -> None:
    """Upgrade a database created by an older IF/GO in place. Idempotent.

    SQLite cannot alter a CHECK constraint, so an inventory table whose kind
    check predates activities is rebuilt (copy rows, swap tables).
    """
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='inventory'").fetchone()
    if sql and "'activity'" not in sql[0]:
        old_cols = _columns(conn, "inventory")
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS inventory_new")
            create = SCHEMA.split("CREATE TABLE IF NOT EXISTS inventory (", 1)[1].split(");", 1)[0]
            conn.execute(f"CREATE TABLE inventory_new ({create})")
            cols = INVENTORY_COLUMNS + (", details" if "details" in old_cols else "")
            conn.execute(f"INSERT INTO inventory_new ({cols}) SELECT {cols} FROM inventory")
            conn.execute("DROP TABLE inventory")
            conn.execute("ALTER TABLE inventory_new RENAME TO inventory")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
    if "details" not in _columns(conn, "inventory"):
        conn.execute("ALTER TABLE inventory ADD COLUMN details TEXT NOT NULL DEFAULT '{}'")
    if "preferences" not in _columns(conn, "trips"):
        conn.execute("ALTER TABLE trips ADD COLUMN preferences TEXT NOT NULL DEFAULT '{}'")
    if "slot" not in _columns(conn, "bookings"):
        conn.execute("ALTER TABLE bookings ADD COLUMN slot TEXT")
    # Bookings made before slots were stored: infer the leg once, from the trip as it is now, so a
    # later change of cities cannot relabel the old return as outbound. Idempotent (NULLs only).
    conn.execute("""
        UPDATE bookings SET slot = (
            SELECT CASE i.kind WHEN 'hotel' THEN 'stay' WHEN 'activity' THEN 'activity:' || i.id
                   ELSE CASE WHEN lower(COALESCE(i.origin, '')) = lower(t.destination) THEN 'return' ELSE 'outbound' END
                   END
            FROM inventory i JOIN trips t ON t.id = bookings.trip_id WHERE i.id = bookings.inventory_id)
        WHERE slot IS NULL AND EXISTS (SELECT 1 FROM inventory i WHERE i.id = bookings.inventory_id)
          AND EXISTS (SELECT 1 FROM trips t WHERE t.id = bookings.trip_id)""")


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or default_db_path()), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def row(cur) -> dict | None:
    r = cur.fetchone()
    return dict(r) if r else None
