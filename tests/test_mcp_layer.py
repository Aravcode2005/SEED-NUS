"""MCP-layer and voice-flow tests (written independently of test_spec_codex.py).

The MCP tests launch the real server over stdio with a temporary database, the
same way Claude Desktop / Claude Code would, and check the contract the jury's
assistant relies on: every tool exists and is described, and every failure is
a plain-words error, never a crash or raw validation dump.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from ifgo import engine as e
from ifgo.db import connect
from ifgo.seed import seed

ROOT = Path(__file__).resolve().parent.parent

NEW_TOOLS = {"search_flights", "search_stays", "search_activities", "set_preferences", "compare_options",
             "book_item", "change_booking", "cancel_booking", "update_trip", "get_trip_summary", "reset_demo_data"}
KEPT_TOOLS = {"get_status", "create_trip", "set_total_budget", "evaluate_portfolio", "explain_trip",
              "detect_conflicts", "set_event_status", "update_event_likelihood", "request_booking",
              "request_cancellation", "request_modification", "approve_action", "reject_action",
              "list_pending_approvals", "get_ledger", "reconcile", "search_inventory"}


# ------------------------------------------------------------------ MCP over stdio
def run_mcp(tmp_path, script):
    """Run `script(client)` against a fresh server process (empty scenario)."""
    params = StdioServerParameters(command=sys.executable, args=["-m", "ifgo.server"], cwd=str(ROOT),
                                   env={**os.environ, "IFGO_DB": str(tmp_path / "mcp.db"), "IFGO_SCENARIO": "empty"})

    async def main():
        async with Client(params) as client:
            return await script(client)
    return asyncio.run(main())


def payload(res):
    data = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if data is None:
        data = json.loads(res.content[0].text)
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    return data


def test_tools_are_listed_and_described(tmp_path):
    async def script(c):
        return (await c.list_tools()).tools
    tools = run_mcp(tmp_path, script)
    names = {t.name for t in tools}
    assert NEW_TOOLS | KEPT_TOOLS <= names
    assert "reset_demo" not in names  # replaced by reset_demo_data: one reset tool
    for t in tools:
        assert t.description and len(t.description) > 30, t.name


def test_bad_ids_give_plain_errors_over_mcp(tmp_path):
    calls = [("get_trip_summary", {"trip_id": "T-XYZ"}), ("update_trip", {"trip_id": "T-XYZ", "end_date": "2026-12-24"}),
             ("compare_options", {"trip_id": "T-XYZ", "leg": "stay"}), ("book_item", {"trip_id": "T-XYZ", "item_ids": ["X"]}),
             ("set_preferences", {"trip_id": "T-XYZ", "refundable_only": True}), ("explain_trip", {"trip_id": "T-XYZ"}),
             ("get_ledger", {"trip_id": "T-XYZ"}), ("change_booking", {"booking_id": "BK-9999", "new_item_id": "X"}),
             ("cancel_booking", {"booking_id": "BK-9999"}), ("approve_action", {"authorization_token": "AUTH-NOPE"})]

    async def script(c):
        return [(name, payload(await c.call_tool(name, args))) for name, args in calls]
    for name, data in run_mcp(tmp_path, script):
        assert isinstance(data, dict) and "error" in data, (name, data)
        assert "Traceback" not in data["error"] and len(data["error"]) > 10


def test_missing_and_mistyped_arguments_read_as_plain_words(tmp_path):
    async def script(c):
        return (await c.call_tool("create_trip", {"title": "x"}),
                await c.call_tool("compare_options", {"trip_id": "T-1", "leg": "sideways"}))
    for res in run_mcp(tmp_path, script):
        text = res.content[0].text
        assert getattr(res, "is_error", None) or getattr(res, "isError", None)
        assert text.startswith("Invalid input for ") and "pydantic" not in text and "Nothing was changed" in text


def test_full_voice_flow_over_mcp(tmp_path):
    """Plan, book item by item, change, cancel and check the money, all through MCP tools."""
    async def script(c):
        async def call(tool, **args):
            data = payload(await c.call_tool(tool, args))
            assert not (isinstance(data, dict) and "error" in data), (tool, data)
            return data

        await call("reset_demo_data", scenario="empty")
        trip = await call("create_trip", title="Goa", origin="mumbai", destination="goa",
                          start_date="2026-12-20", end_date="2026-12-23", budget_cap=40000)
        tid = trip["id"]
        await call("set_preferences", trip_id=tid, transport="flight", departure_time="morning", interests=["beach"])
        picks = []
        for leg in ("outbound", "return", "stay", "activities"):
            cmp = await call("compare_options", trip_id=tid, leg=leg)
            assert cmp["options"] and cmp["recommendation"]
            picks.append(cmp["options"][0]["id"])
        for item in picks:
            auth = await call("book_item", trip_id=tid, item_ids=[item])
            assert (await call("approve_action", authorization_token=auth["authorization_token"]))["result"] == "SUCCESS"
        upd = await call("update_trip", trip_id=tid, end_date="2026-12-24")
        for a in upd["affected_bookings"]:
            auth = await call("change_booking", booking_id=a["booking_id"], new_item_id=a["closest_match"])
            assert (await call("approve_action", authorization_token=auth["authorization_token"]))["result"] == "SUCCESS"
        return await call("get_trip_summary", trip_id=tid)
    summary = run_mcp(tmp_path, script)
    m = summary["money"]
    assert summary["missing"] == [] and summary["pending_approvals"] == []
    assert m["equation_holds"] and summary["reconciled"]["balanced"] and m["within_budget"]
    assert m["charges"] - m["refunds"] + m["fees"] == pytest.approx(m["net_spent"])
    assert "Books balance" in summary["headline"] and "₹" in summary["headline"]
    assert summary["itinerary"][-1]["date"] == "2026-12-24"


# ------------------------------------------------------------------ engine behaviour
@pytest.fixture
def empty(tmp_path):
    c = connect(tmp_path / "e.db")
    seed(c, force=True, scenario="empty")
    return c


def goa(conn, cap=40000, **kw):
    return e.create_trip(conn, "Goa", "Mumbai", "Goa", "2026-12-20", "2026-12-23", cap, 3, **kw)["id"]


def approve(conn, auth):
    res = e.approve_action(conn, auth["authorization_token"])
    assert res["result"] == "SUCCESS", res
    return res


def test_restart_does_not_wipe_a_hosted_database(tmp_path):
    c = connect(tmp_path / "h.db")
    assert seed(c, scenario="empty")
    goa(c)
    assert not seed(c, scenario="empty")  # server restart: nothing re-seeded
    assert len(e.status(c)["trips"]) == 1


def test_morning_flight_wins_even_with_cheap_trains_in_the_market(empty):
    tid = goa(empty)
    e.set_preferences(empty, tid, departure_time="morning")
    best = e.compare_options(empty, tid, "outbound")["options"][0]
    assert best["kind"] == "flight" and best["departure_time"] < "12:00"


def test_compare_validates_top_and_leg(empty):
    tid = goa(empty)
    with pytest.raises(e.IfGoError, match="top"):
        e.compare_options(empty, tid, "stay", top=0)
    with pytest.raises(e.IfGoError, match="leg"):
        e.compare_options(empty, tid, "sideways")
    assert e.compare_options(empty, tid, "hotel")["leg"] == "stay"  # spoken synonyms are accepted


def test_activity_swaps_only_for_activity(empty):
    tid = goa(empty)
    acts = e.search_activities(empty, "Goa", "2026-12-21")
    flight = e.search_flights(empty, "Mumbai", "Goa", "2026-12-20")[0]
    approve(empty, e.book_item(empty, tid, [acts[0]["id"], flight["id"]]))
    bk = {b["inventory_id"]: b["id"] for b in e.explain(empty, tid)["bookings"]}
    approve(empty, e.change_booking(empty, bk[acts[0]["id"]], acts[1]["id"]))
    with pytest.raises(e.IfGoError, match="like for like"):
        e.change_booking(empty, bk[flight["id"]], acts[2]["id"])
    assert e.reconcile(empty)["balanced"]


def test_two_stays_in_one_request_are_refused(empty):
    tid = goa(empty)
    stays = e.search_stays(empty, "Goa", "2026-12-20", "2026-12-23")
    with pytest.raises(e.IfGoError, match="one of each"):
        e.book_item(empty, tid, [stays[0]["id"], stays[1]["id"]])


def test_package_on_a_booked_trip_points_to_book_item(empty):
    tid = goa(empty)
    approve(empty, e.request_booking(empty, tid))
    with pytest.raises(e.IfGoError, match="book_item"):
        e.request_booking(empty, tid)


def test_destination_change_flags_everything_with_new_city_replacements(empty):
    tid = goa(empty)
    approve(empty, e.request_booking(empty, tid, package="cheapest"))
    res = e.update_trip(empty, tid, destination="Kochi")
    assert {a["slot"] for a in res["affected_bookings"]} == {"outbound", "return", "stay"}
    for a in res["affected_bookings"]:
        assert a["replacements"], a
        assert all("COK" in r for r in a["replacements"]), a
    assert e.get_trip(empty, tid)["destination"] == "Kochi"


def test_update_trip_needs_a_change_and_adjusts_auto_budget(empty):
    tid = goa(empty)
    with pytest.raises(e.IfGoError, match="Nothing to change"):
        e.update_trip(empty, tid)
    e.update_trip(empty, tid, budget_cap=50000)
    assert e.total_budget(empty) == 50000


def test_manual_budget_is_not_touched_by_new_trips(empty):
    e.set_total_budget(empty, 25000)
    goa(empty)
    assert e.total_budget(empty) == 25000


def test_booked_trip_with_gaps_keeps_and_lists_missing(empty):
    tid = goa(empty)
    approve(empty, e.book_item(empty, tid, [e.search_flights(empty, "Mumbai", "Goa", "2026-12-20")[0]["id"]]))
    v = next(t for t in e.evaluate_portfolio(empty)["trips"] if t["trip_id"] == tid)
    assert v["verdict"] == "KEEP" and v["missing"] == ["return", "stay"]
    assert any("not booked yet" in r for r in v["reasons"])
    assert e.trip_summary(empty, tid)["missing"] == ["No return booked yet", "No stay booked yet"]


def test_summary_lists_pending_approvals_for_its_trip_only(empty):
    a, b = goa(empty), goa(empty)
    item = e.search_flights(empty, "Mumbai", "Goa", "2026-12-20")[0]["id"]
    tok = e.book_item(empty, a, [item])["authorization_token"]
    assert [p["token"] for p in e.trip_summary(empty, a)["pending_approvals"]] == [tok]
    assert e.trip_summary(empty, b)["pending_approvals"] == []


def test_over_budget_change_is_warned_not_blocked(empty):
    tid = goa(empty, cap=6000)
    stays = e.search_stays(empty, "Goa", "2026-12-20", "2026-12-23")
    approve(empty, e.book_item(empty, tid, [stays[0]["id"]]))
    bk = e.explain(empty, tid)["bookings"][0]["id"]
    auth = e.change_booking(empty, bk, stays[-1]["id"])
    assert "over trip budget" in auth["summary"]


def test_spoken_ids_are_forgiving(empty):
    tid = goa(empty)
    assert e.trip_summary(empty, tid.lower())["trip_id"] == tid
    assert e.search_flights(empty, "bombay", "GOA", "2026-12-20")[0]["origin"] == "Mumbai"


def test_city_table_and_unknown_city(empty):
    from ifgo import market
    assert len(market.CITIES) >= 80
    assert market.distance_km("Mumbai", "Goa") == pytest.approx(440, abs=60)
    assert 350 <= market.distance_km("Xyzville", "Mumbai") <= 1800
    assert e.search_flights(empty, "Delhi", "Zurich", "2026-12-20")[0]["price"] > 30000  # international pricing


def test_every_tool_call_is_audited(tmp_path):
    async def script(c):
        await c.call_tool("set_total_budget", {"amount": 50000})
        await c.call_tool("explain_trip", {"trip_id": "T-NOPE-9"})  # plain error, still audited
        await c.call_tool("reset_demo_data", {"scenario": "empty"})
    run_mcp(tmp_path, script)
    conn = connect(tmp_path / "mcp.db")
    log = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id")]
    assert [r["tool"] for r in log] == ["set_total_budget", "explain_trip", "reset_demo_data"]
    assert json.loads(log[0]["args"]) == {"amount": 50000}
    assert log[0]["ok"] == 1 and log[1]["ok"] == 0 and "error" in json.loads(log[1]["result"])
    assert json.loads(log[2]["args"]) == {"scenario": "empty"}  # the inner helper is not recorded
    assert all(r["duration_ms"] >= 0 for r in log)
