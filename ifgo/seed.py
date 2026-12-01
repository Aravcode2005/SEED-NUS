"""Demo data: a student in Delhi juggling three uncertain trips.

* Mumbai internship interview: confirmed, top priority.
* Bangalore hackathon: only if selected (priority 3).
* Pune conference: only if the paper is accepted (priority 4); overlaps the hackathon.
"""
from __future__ import annotations

import sqlite3

TOTAL_BUDGET = 30000.0  # INR

# id, kind, provider, origin, destination, depart, arrive, price, seats,
# refundable, cancel_fee_pct, price_trend
INVENTORY = [
    # Delhi -> Mumbai (interview 2026-12-10..12)
    ("FL-DM-101", "flight", "SkyIndigo", "Delhi", "Mumbai", "2026-12-10", "2026-12-10", 5400, 9, 1, 15, 12),
    ("FL-DM-102", "flight", "AirVistara", "Delhi", "Mumbai", "2026-12-10", "2026-12-10", 4200, 3, 0, 100, 18),
    ("TR-DM-201", "train", "Rajdhani", "Delhi", "Mumbai", "2026-12-09", "2026-12-10", 2900, 40, 1, 10, 5),
    ("FL-MD-103", "flight", "SkyIndigo", "Mumbai", "Delhi", "2026-12-12", "2026-12-12", 5100, 12, 1, 15, 10),
    ("TR-MD-202", "train", "Rajdhani", "Mumbai", "Delhi", "2026-12-12", "2026-12-13", 2900, 35, 1, 10, 5),
    ("HT-MUM-301", "hotel", "StayEasy Andheri", None, "Mumbai", "2026-12-10", "2026-12-12", 3600, 5, 1, 0, 8),
    # Delhi -> Bangalore (hackathon 2026-12-18..20)
    ("FL-DB-104", "flight", "SkyIndigo", "Delhi", "Bangalore", "2026-12-18", "2026-12-18", 6200, 6, 1, 20, 25),
    ("FL-DB-105", "flight", "AkasaAir", "Delhi", "Bangalore", "2026-12-18", "2026-12-18", 4800, 4, 0, 100, 30),
    ("FL-BD-106", "flight", "AkasaAir", "Bangalore", "Delhi", "2026-12-20", "2026-12-20", 5000, 8, 1, 20, 20),
    ("HT-BLR-302", "hotel", "Koramangala Inn", None, "Bangalore", "2026-12-18", "2026-12-20", 4000, 3, 1, 0, 10),
    # Delhi -> Pune (conference 2026-12-19..21) - overlaps Bangalore
    ("FL-DP-107", "flight", "AirVistara", "Delhi", "Pune", "2026-12-19", "2026-12-19", 5600, 10, 1, 15, 8),
    ("FL-PD-108", "flight", "AirVistara", "Pune", "Delhi", "2026-12-21", "2026-12-21", 5300, 10, 1, 15, 8),
    ("HT-PUN-303", "hotel", "Koregaon Suites", None, "Pune", "2026-12-19", "2026-12-21", 4400, 6, 1, 0, 5),
]

EVENTS = [
    ("hackathon_selection", "Selected for the Bangalore hackathon finals", "pending", 0.6),
    ("paper_acceptance", "Paper accepted at the Pune systems conference", "pending", 0.4),
]

TRIPS = [
    # id, title, origin, dest, start, end, cap, priority, condition, needs_hotel
    ("T-MUM", "Internship interview, Mumbai", "Delhi", "Mumbai", "2026-12-10", "2026-12-12", 14000, 5, None, 1),
    ("T-BLR", "Hackathon finals, Bangalore", "Delhi", "Bangalore", "2026-12-18", "2026-12-20", 16000, 3, "hackathon_selection", 1),
    ("T-PUN", "Systems conference, Pune", "Delhi", "Pune", "2026-12-19", "2026-12-21", 16000, 4, "paper_acceptance", 1),
]


def seed(conn: sqlite3.Connection, force: bool = False) -> bool:
    """Load demo data. Returns True if data was written."""
    if not force and conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]:
        return False
    for t in ("decisions", "authorizations", "ledger", "bookings", "trips", "events", "inventory", "settings"):
        conn.execute(f"DELETE FROM {t}")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        conn.execute("DELETE FROM sqlite_sequence")
    conn.executemany("INSERT INTO inventory VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", INVENTORY)
    conn.executemany("INSERT INTO events (key, description, status, likelihood) VALUES (?,?,?,?)", EVENTS)
    conn.executemany(
        "INSERT INTO trips (id,title,origin,destination,start_date,end_date,budget_cap,priority,"
        "condition_event,needs_hotel) VALUES (?,?,?,?,?,?,?,?,?,?)", TRIPS)
    conn.execute("INSERT INTO settings VALUES ('total_budget', ?)", (str(TOTAL_BUDGET),))
    conn.execute("UPDATE trips SET status='eligible' WHERE condition_event IS NULL")
    return True
