"""Acceptance tests for the IF/GO hackathon specification."""

import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from ifgo import db, engine, seed


START = "2026-12-20"
END = "2026-12-23"
EXTENDED_END = "2026-12-24"
ORIGIN = "Mumbai"
DESTINATION = "Goa"
INVENTORY_COLUMNS = (
    "id, kind, provider, origin, destination, depart_date, arrive_date, "
    "price, seats, refundable, cancel_fee_pct, price_trend"
)


@pytest.fixture
def database(tmp_path):
    def open_scenario(scenario, filename="ifgo.db"):
        conn = db.connect(tmp_path / filename)
        seed.seed(conn, force=True, scenario=scenario)
        connections.append(conn)
        return conn

    connections = []
    yield open_scenario
    for conn in connections:
        conn.close()


@pytest.fixture
def empty(database):
    return database("empty")


def create_goa_trip(conn, budget_cap=40000):
    return engine.create_trip(
        conn, "Goa holiday", ORIGIN, DESTINATION, START, END, budget_cap, priority=3
    )["id"]


def market_searches(conn, city):
    return {
        "flights": engine.search_flights(conn, ORIGIN, city, START),
        "stays": engine.search_stays(conn, city, START, END),
        "activities": engine.search_activities(conn, city, START),
    }


@pytest.mark.parametrize("city", ["Goa", "Srinagar", "Zurich", "Xyzville"])
def test_market_coverage_and_determinism(database, empty, city):
    first = market_searches(empty, city)
    repeated = market_searches(empty, city)
    fresh_db = market_searches(database("empty", "independent.db"), city)

    for kind, options in first.items():
        assert options, f"No {kind} found for {city}"
        expected = [(item["id"], item["price"]) for item in options]
        assert len({item_id for item_id, _ in expected}) == len(expected)
        assert all(price > 0 for _, price in expected)
        assert [(item["id"], item["price"]) for item in repeated[kind]] == expected
        assert [(item["id"], item["price"]) for item in fresh_db[kind]] == expected


@pytest.mark.parametrize(
    "kind, origin, destination, date, checkout, search, args",
    [
        ("flight", "Delhi", "Mumbai", "2026-12-10", "2026-12-10",
         "search_flights", ("Delhi", "Mumbai", "2026-12-10")),
        ("flight", "Mumbai", "Delhi", "2026-12-12", "2026-12-12",
         "search_flights", ("Mumbai", "Delhi", "2026-12-12")),
        ("hotel", None, "Mumbai", "2026-12-10", "2026-12-12",
         "search_stays", ("Mumbai", "2026-12-10", "2026-12-12")),
    ],
    ids=["outbound", "return", "stay"],
)
def test_seeded_delhi_mumbai_inventory_is_not_augmented(
    database, kind, origin, destination, date, checkout, search, args
):
    conn = database("student_demo")
    query = """
        SELECT id, price FROM inventory
        WHERE kind = ? AND origin IS ? AND destination = ?
          AND depart_date = ? AND arrive_date = ?
        ORDER BY price, id
    """
    params = (kind, origin, destination, date, checkout)
    seeded = [tuple(row) for row in conn.execute(query, params)]
    assert seeded
    results = getattr(engine, search)(conn, *args)
    assert [(item["id"], item["price"]) for item in results] == seeded
    assert [tuple(row) for row in conn.execute(query, params)] == seeded


def confirmed_bookings(conn, trip_id):
    return {
        row["inventory_id"]: row["id"]
        for row in conn.execute(
            "SELECT inventory_id, id FROM bookings WHERE trip_id=? AND status='confirmed'",
            (trip_id,),
        )
    }


def approve(conn, request):
    result = engine.approve_action(conn, request["authorization_token"])
    assert result["result"] == "SUCCESS", result
    return result


def book(conn, trip_id, item_id):
    approve(conn, engine.book_item(conn, trip_id, [item_id]))
    return confirmed_bookings(conn, trip_id)[item_id]


def test_incremental_booking_guards_stay_and_activity_slots(empty):
    trip_id = create_goa_trip(empty)
    market = market_searches(empty, DESTINATION)
    flight = market["flights"][0]
    stay, other_stay = market["stays"][:2]
    activity, other_activity = market["activities"][:2]
    items = (flight, stay, activity, other_activity)
    for item in items:
        book(empty, trip_id, item["id"])

    confirmed = confirmed_bookings(empty, trip_id)
    assert set(confirmed) == {item["id"] for item in items}
    spent = engine.trip_summary(empty, trip_id)["money"]["net_spent"]
    assert spent == pytest.approx(sum(item["price"] for item in items))
    ledger_count = empty.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]

    for duplicate in (other_stay, activity):
        with pytest.raises(engine.IfGoError, match="(?i)already booked"):
            request = engine.book_item(empty, trip_id, [duplicate["id"]])
            engine.approve_action(empty, request["authorization_token"])
        assert engine.trip_summary(empty, trip_id)["money"]["net_spent"] == spent
        assert empty.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == ledger_count
        assert confirmed_bookings(empty, trip_id) == confirmed
        assert engine.reconcile(empty)["balanced"]


def test_extending_trip_replaces_return_and_stay_with_reconciliation(empty):
    conn = empty
    trip_id = create_goa_trip(conn)
    outbound = engine.search_flights(conn, ORIGIN, DESTINATION, START)[0]
    return_flight = engine.search_flights(conn, DESTINATION, ORIGIN, END)[0]
    stay = engine.search_stays(conn, DESTINATION, START, END)[0]
    activity = engine.search_activities(conn, DESTINATION, START)[0]
    outbound_booking = book(conn, trip_id, outbound["id"])
    return_booking = book(conn, trip_id, return_flight["id"])
    stay_booking = book(conn, trip_id, stay["id"])
    activity_booking = book(conn, trip_id, activity["id"])
    before = confirmed_bookings(conn, trip_id)
    money_before = engine.trip_summary(conn, trip_id)["money"]

    result = engine.update_trip(conn, trip_id, end_date=EXTENDED_END)
    assert result["trip"]["id"] == trip_id
    assert result["trip"]["end_date"] == EXTENDED_END
    assert "change_booking" in result["next_step"]
    affected = {entry["booking_id"]: entry for entry in result["affected_bookings"]}
    assert len(result["affected_bookings"]) == 2
    assert set(affected) == {return_booking, stay_booking}
    assert confirmed_bookings(conn, trip_id) == before
    assert engine.trip_summary(conn, trip_id)["money"] == money_before

    expected = {
        return_booking: (
            return_flight["id"],
            "return",
            conn.execute(
                "SELECT id, price FROM inventory WHERE kind='flight' AND origin=? "
                "AND destination=? AND depart_date=? AND seats>0",
                (DESTINATION, ORIGIN, EXTENDED_END),
            ),
        ),
        stay_booking: (
            stay["id"],
            "stay",
            conn.execute(
                "SELECT id, price FROM inventory WHERE kind='hotel' AND destination=? "
                "AND depart_date<=? AND arrive_date>=? AND seats>0",
                (DESTINATION, START, EXTENDED_END),
            ),
        ),
    }
    replacements_used = {}
    for booking_id, (old_item, slot, candidates) in expected.items():
        entry = affected[booking_id]
        assert entry["inventory_id"] == old_item
        assert entry["slot"] == slot
        assert entry["reason"].strip()
        replacements = entry["replacements"]
        assert 1 <= len(replacements) <= 3
        assert len(set(replacements)) == len(replacements)
        prices = {item["id"]: item["price"] for item in candidates}
        assert set(replacements) <= prices.keys()
        assert old_item not in replacements
        assert [prices[item_id] for item_id in replacements] == sorted(prices.values())[
            :len(replacements)
        ]

        replacement = replacements[0]
        approve(conn, engine.change_booking(conn, booking_id, replacement))
        confirmed = confirmed_bookings(conn, trip_id)
        assert old_item not in confirmed
        assert replacement in confirmed
        replacements_used[replacement] = confirmed[replacement]
        assert engine.reconcile(conn)["balanced"]

    assert confirmed_bookings(conn, trip_id) == {
        outbound["id"]: outbound_booking,
        activity["id"]: activity_booking,
        **replacements_used,
    }


def insert_test_flight(conn, item_id, time_of_day, price, refundable=True):
    conn.execute(
        f"INSERT INTO inventory ({INVENTORY_COLUMNS}, details) "
        "VALUES (?, 'flight', 'Test Air', ?, ?, ?, ?, ?, 10, ?, ?, 0, ?)",
        (
            item_id, ORIGIN, DESTINATION, START, START, price, int(refundable),
            10 if refundable else 100,
            json.dumps({"departure_time": time_of_day, "duration_min": 70, "stops": 0}),
        ),
    )


@pytest.fixture
def preference_market(empty):
    trip_id = create_goa_trip(empty)
    empty.execute(
        # Trains are outbound options too unless transport is set (spec: hard filters only when set).
        "DELETE FROM inventory WHERE kind IN ('flight','train') AND origin=? AND destination=? "
        "AND depart_date=?",
        (ORIGIN, DESTINATION, START),
    )
    insert_test_flight(empty, "TEST-AFTERNOON", "14:30", 2500)
    insert_test_flight(empty, "TEST-MORNING", "08:15", 2500)
    insert_test_flight(empty, "TEST-NONREFUNDABLE", "18:45", 2000, refundable=False)
    return empty, trip_id


def test_refundable_only_excludes_nonrefundable_options(preference_market):
    conn, trip_id = preference_market
    baseline = engine.compare_options(conn, trip_id, "outbound", top=10)
    assert "TEST-NONREFUNDABLE" in {item["id"] for item in baseline["options"]}
    trip = engine.set_preferences(conn, trip_id, refundable_only=True)
    assert trip["preferences"]["refundable_only"] is True
    filtered = engine.compare_options(conn, trip_id, "outbound", top=10)
    assert {item["id"] for item in filtered["options"]} == {"TEST-MORNING", "TEST-AFTERNOON"}


def test_morning_preference_ranks_morning_first(preference_market):
    conn, trip_id = preference_market
    engine.set_preferences(conn, trip_id, refundable_only=True, departure_time="morning")
    result = engine.compare_options(conn, trip_id, "outbound", top=2)
    first, second = result["options"]
    assert (first["id"], second["id"]) == ("TEST-MORNING", "TEST-AFTERNOON")
    assert 0 <= second["score"] <= first["score"] <= 100
    assert any("morning" in reason.lower() for reason in first["reasons"])
    assert result["recommendation"].strip()


def test_trip_summary_reconciles_booking_change_and_cancellation(empty):
    trip_id = create_goa_trip(empty, budget_cap=1300)
    insert_test_flight(empty, "FIRST-FARE", "08:00", 1000)
    insert_test_flight(empty, "SECOND-FARE", "10:00", 1600)

    def check_money(charges, refunds, fees, spent, within_budget):
        summary = engine.trip_summary(empty, trip_id)
        money = summary["money"]
        assert money["charges"] == pytest.approx(charges)
        assert money["refunds"] == pytest.approx(refunds)
        assert money["fees"] == pytest.approx(fees)
        assert money["net_spent"] == pytest.approx(spent)
        assert money["charges"] - money["refunds"] + money["fees"] == pytest.approx(
            money["net_spent"]
        )
        assert money["trip_budget"] == 1300
        assert money["remaining"] == pytest.approx(1300 - spent)
        assert money["within_budget"] is within_budget
        assert money["equation"]
        assert summary["reconciled"]["balanced"]

    first_booking = book(empty, trip_id, "FIRST-FARE")
    check_money(1000, 0, 0, 1000, True)
    approve(empty, engine.change_booking(empty, first_booking, "SECOND-FARE"))
    check_money(2600, 1000, 100, 1700, False)
    second_booking = confirmed_bookings(empty, trip_id)["SECOND-FARE"]
    approve(empty, engine.cancel_booking(empty, booking_id=second_booking))
    check_money(2600, 2600, 260, 260, True)


def test_empty_scenario_adds_trip_cap_to_auto_budget(empty):
    trip_id = create_goa_trip(empty)
    portfolio = engine.evaluate_portfolio(empty)
    assert portfolio["budget"]["total_budget"] == 40000
    trip = next(item for item in portfolio["trips"] if item["trip_id"] == trip_id)
    assert trip["verdict"] not in {"OVER_BUDGET", "NO_AVAILABILITY"}


@pytest.mark.parametrize("operation", ["trip_summary", "compare_options", "update_trip"])
def test_unknown_trip_error_mentions_id(empty, operation):
    trip_id = "T-DOES-NOT-EXIST"
    args = ("outbound",) if operation == "compare_options" else ()
    with pytest.raises(engine.IfGoError, match=trip_id):
        getattr(engine, operation)(empty, trip_id, *args)


@pytest.mark.parametrize("operation, args", [
    ("search_flights", (ORIGIN, DESTINATION, "bad-date")),
    ("search_stays", (DESTINATION, START, "2026-02-30")),
    ("search_activities", (DESTINATION, "bad-date")),
    ("create_trip", ("Bad dates", ORIGIN, DESTINATION, "bad-date", END, 40000, 3)),
])
def test_bad_dates_are_plain_engine_errors(empty, operation, args):
    with pytest.raises(engine.IfGoError) as error:
        getattr(engine, operation)(empty, *args)
    assert str(error.value).strip()


@pytest.mark.parametrize("bad_end", ["bad-date", "2026-12-19"])
def test_update_trip_rejects_bad_dates_without_saving(empty, bad_end):
    trip_id = create_goa_trip(empty)
    with pytest.raises(engine.IfGoError) as error:
        engine.update_trip(empty, trip_id, end_date=bad_end)
    assert str(error.value).strip()
    assert empty.execute("SELECT end_date FROM trips WHERE id=?", (trip_id,)).fetchone()[0] == END


# Original DDL, kept independent of the schema under test.
OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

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

CREATE TABLE IF NOT EXISTS events (
    key         TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','rejected')),
    likelihood  REAL NOT NULL DEFAULT 0.5,  -- traveller's estimate, 0..1
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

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
"""


def test_connect_migrates_old_inventory_and_is_idempotent(tmp_path):
    path = tmp_path / "old.db"
    old_flight = ("OLD-FLIGHT", "flight", "Old Air", ORIGIN, DESTINATION,
                  START, START, 2300, 9, 1, 15, 3)
    old_stay = ("OLD-STAY", "hotel", "Old Inn", None, DESTINATION,
                START, END, 4500, 4, 0, 100, 2)
    new_activity = ("NEW-ACTIVITY", "activity", "Museum tour", None, DESTINATION,
                    START, START, 800, 12, 1, 0, 0)
    insert = f"INSERT INTO inventory ({INVENTORY_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(OLD_SCHEMA)
        conn.executemany(insert, (old_flight, old_stay))
        conn.execute(
            "INSERT INTO trips (id,title,origin,destination,start_date,end_date,budget_cap,"
            "priority,status) VALUES ('OLD-TRIP','Old trip',?,?,?,?,40000,3,'booked')",
            (ORIGIN, DESTINATION, START, END),
        )
        conn.execute(
            "INSERT INTO bookings (id,trip_id,inventory_id,price_paid,status) "
            "VALUES ('OLD-BOOKING','OLD-TRIP','OLD-FLIGHT',2300,'confirmed')"
        )
        conn.execute("INSERT INTO settings VALUES ('total_budget', '30000')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, new_activity)

    def snapshot(conn):
        return {
            table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in ("inventory", "trips", "bookings", "settings")
        }

    with closing(db.connect(path)) as conn:
        assert [tuple(row) for row in conn.execute(
            f"SELECT {INVENTORY_COLUMNS} FROM inventory ORDER BY id"
        )] == [old_flight, old_stay]
        assert [json.loads(row["details"]) for row in conn.execute(
            "SELECT details FROM inventory"
        )] == [{}, {}]
        trip = conn.execute(
            "SELECT id, title, status, preferences FROM trips"
        ).fetchone()
        assert tuple(trip)[:3] == ("OLD-TRIP", "Old trip", "booked")
        assert json.loads(trip["preferences"]) == {}
        booking = conn.execute(
            "SELECT id, trip_id, inventory_id, price_paid, status FROM bookings"
        ).fetchone()
        assert tuple(booking) == ("OLD-BOOKING", "OLD-TRIP", "OLD-FLIGHT", 2300, "confirmed")
        assert conn.execute(
            "SELECT value FROM settings WHERE key='total_budget'"
        ).fetchone()[0] == "30000"
        conn.execute(insert, new_activity)
        conn.commit()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        migrated = snapshot(conn)
        assert len(migrated["inventory"]) == 3

    with closing(db.connect(path)) as conn:
        assert snapshot(conn) == migrated
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


PUBLIC_HOST = "judge.example"
MCP_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "spec-test", "version": "1"},
    },
}


@pytest.mark.parametrize("allowed", [False, True], ids=["default", "allowlisted"])
def test_web_public_host_for_api_and_mcp(tmp_path, allowed):
    env = os.environ.copy()
    env.pop("PORT", None)
    env.pop("IFGO_ALLOWED_HOSTS", None)
    env.update(IFGO_DB=str(tmp_path / "web.db"), IFGO_SCENARIO="empty")
    if allowed:
        env["IFGO_ALLOWED_HOSTS"] = PUBLIC_HOST

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    def request(method, path, host, payload=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        with closing(conn):
            conn.request(
                method, path, body=json.dumps(payload) if payload else None,
                headers={
                    "Host": host,
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )
            with conn.getresponse() as response:
                return response.status

    with subprocess.Popen(
        [sys.executable, "-m", "ifgo.web", "--port", str(port)],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as server:
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                assert server.poll() is None, f"IF/GO web exited with {server.returncode}"
                try:
                    status = request("GET", "/api/status", f"localhost:{port}")
                except OSError:
                    time.sleep(0.05)
                    continue
                assert status == 200
                break
            else:
                pytest.fail("IF/GO web did not start within 10 seconds")

            assert request("GET", "/api/status", PUBLIC_HOST) == (200 if allowed else 403)
            status = request("POST", "/mcp", PUBLIC_HOST, MCP_INITIALIZE)
            assert status == (200 if allowed else 421)
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
