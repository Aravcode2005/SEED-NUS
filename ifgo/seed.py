"""Demo data and reset scenarios.

Scenarios:
* ``student_demo`` (default): the story below, ₹30,000 manual budget.
* ``empty``: a clean traveller: no trips, no events, no inventory (the market
  in ``market.py`` fills it on demand) and budget mode ``auto``.

The student demo: a student in Delhi juggling three uncertain trips.

* Mumbai internship interview: confirmed, top priority.
* Bangalore hackathon: only if selected (priority 3).
* Pune conference: only if the paper is accepted (priority 4); overlaps the hackathon.
"""
from __future__ import annotations

import json
import sqlite3

SCENARIOS = ("empty", "student_demo")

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


# Display details (departure times, ratings) for the hand-written demo inventory.
DETAILS = {
    "FL-DM-101": {"carrier": "SkyIndigo", "departure_time": "07:10", "arrival_time": "09:20", "duration_min": 130, "stops": 0, "fare": "Flex"},
    "FL-DM-102": {"carrier": "AirVistara", "departure_time": "19:30", "arrival_time": "21:45", "duration_min": 135, "stops": 0, "fare": "Saver"},
    "TR-DM-201": {"carrier": "Rajdhani", "departure_time": "16:55", "arrival_time": "08:35", "duration_min": 940, "stops": 6, "fare": "3A sleeper", "overnight": True},
    "FL-MD-103": {"carrier": "SkyIndigo", "departure_time": "18:45", "arrival_time": "21:00", "duration_min": 135, "stops": 0, "fare": "Flex"},
    "TR-MD-202": {"carrier": "Rajdhani", "departure_time": "17:00", "arrival_time": "08:50", "duration_min": 950, "stops": 6, "fare": "3A sleeper", "overnight": True},
    "HT-MUM-301": {"name": "StayEasy Andheri", "area": "Andheri", "tier": "mid", "rating": 4.0, "nightly_price": 1800, "nights": 2},
    "FL-DB-104": {"carrier": "SkyIndigo", "departure_time": "06:40", "arrival_time": "09:25", "duration_min": 165, "stops": 0, "fare": "Flex"},
    "FL-DB-105": {"carrier": "AkasaAir", "departure_time": "21:15", "arrival_time": "00:05", "duration_min": 170, "stops": 0, "fare": "Saver"},
    "FL-BD-106": {"carrier": "AkasaAir", "departure_time": "18:20", "arrival_time": "21:05", "duration_min": 165, "stops": 0, "fare": "Flex"},
    "HT-BLR-302": {"name": "Koramangala Inn", "area": "Koramangala", "tier": "mid", "rating": 4.1, "nightly_price": 2000, "nights": 2},
    "FL-DP-107": {"carrier": "AirVistara", "departure_time": "08:05", "arrival_time": "10:15", "duration_min": 130, "stops": 0, "fare": "Flex"},
    "FL-PD-108": {"carrier": "AirVistara", "departure_time": "17:40", "arrival_time": "19:50", "duration_min": 130, "stops": 0, "fare": "Flex"},
    "HT-PUN-303": {"name": "Koregaon Suites", "area": "Koregaon Park", "tier": "upscale", "rating": 4.3, "nightly_price": 2200, "nights": 2},
}

TABLES = ("outbox", "decisions", "authorizations", "ledger", "bookings", "trips", "events", "inventory", "settings")


def seed(conn: sqlite3.Connection, force: bool = False, scenario: str = "student_demo") -> bool:
    """Load a scenario. Without force, only a never-seeded database is written.

    Returns True if data was written.
    """
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario {scenario!r}; use one of {', '.join(SCENARIOS)}.")
    already = (conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
               or conn.execute("SELECT 1 FROM settings WHERE key='scenario'").fetchone())
    if not force and already:
        return False
    conn.execute("BEGIN IMMEDIATE")
    try:
        _load(conn, scenario)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return True


def _load(conn: sqlite3.Connection, scenario: str) -> None:
    for t in TABLES:
        conn.execute(f"DELETE FROM {t}")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        conn.execute("DELETE FROM sqlite_sequence")
    conn.execute("INSERT INTO settings VALUES ('scenario', ?)", (scenario,))
    if scenario == "empty":
        conn.execute("INSERT INTO settings VALUES ('budget_mode', 'auto')")
        conn.execute("INSERT INTO settings VALUES ('total_budget', '0')")
        return
    conn.execute("INSERT INTO settings VALUES ('budget_mode', 'manual')")
    conn.executemany(
        "INSERT INTO inventory (id, kind, provider, origin, destination, depart_date, arrive_date, price, seats, "
        "refundable, cancel_fee_pct, price_trend, details) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(*item, json.dumps(DETAILS.get(item[0], {}))) for item in INVENTORY])
    conn.executemany("INSERT INTO events (key, description, status, likelihood) VALUES (?,?,?,?)", EVENTS)
    conn.executemany(
        "INSERT INTO trips (id,title,origin,destination,start_date,end_date,budget_cap,priority,"
        "condition_event,needs_hotel) VALUES (?,?,?,?,?,?,?,?,?,?)", TRIPS)
    conn.execute("INSERT INTO settings VALUES ('total_budget', ?)", (str(TOTAL_BUDGET),))
    conn.execute("UPDATE trips SET status='eligible' WHERE condition_event IS NULL")
