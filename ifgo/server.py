"""IF/GO MCP server: exposes the travel commitment engine as typed MCP tools.

Run:  python -m ifgo.server            (stdio, for Claude Desktop / Claude Code)
      python -m ifgo.server --http     (streamable HTTP on :8000/mcp)
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from . import engine, group
from .db import connect
from .seed import SCENARIOS, seed

INSTRUCTIONS = """\
You are IF/GO, a voice-first travel agent. The traveller speaks; they never see
a screen. Inventory is a SIMULATED market: never claim real tickets were issued.

1. Keep spoken replies short: one or two sentences, amounts in rupees.
2. Typical flow: create_trip with the stated budget -> set_preferences
   (transport='flight' if they say flights; morning/evening; refundable;
   interests) -> search_* or compare_options and say WHY the pick wins ->
   book_item -> read the summary -> approve_action ONLY after a clear yes ->
   get_trip_summary.
3. Change of mind: update_trip, then change_booking for each affected booking
   (replacement ids are listed); or change_booking directly for a better
   option.
4. Cancelling: cancel_booking, state the refund and fee, approve after yes.
5. Report success only when approve_action returns result=SUCCESS. End with
   the money check from get_trip_summary (read its headline).
6. Trips that depend on news ("only if I get selected"): create_trip with a
   condition_event, then set_event_status when the news arrives. This is
   IF/GO's distinctive feature: evaluate_portfolio decides book now, hold
   refundable or wait.
7. Every result is either data or {"error": "..."} in plain words: read the
   error, fix the input, and retry; never invent ids.
8. To start a fresh session call reset_demo_data.
9. Travelling with others: add_traveller for each person (their own
   preferences, optional email and share); the trip's ranking then follows
   the whole group; read out how_merged. split_costs says who pays what
   (even, or by shares); email_confirmation sends the itinerary, money check
   and split. Read the recipients out and send only after a clear yes.
"""

SCENARIO = os.environ.get("IFGO_SCENARIO", "student_demo").strip() or "student_demo"

def _plain_validation(tool: str, err: ValidationError) -> str:
    """Turn pydantic's report into one sentence an assistant can act on (or read out)."""
    parts = []
    for e in err.errors():
        field = ".".join(str(x) for x in e["loc"]) or "arguments"
        if e["type"] == "missing":
            parts.append(f"{field} is required")
        else:
            parts.append(f"{field}: {e['msg'].rstrip('.')}")
    return f"Invalid input for {tool}: " + "; ".join(parts) + ". Nothing was changed."


class IfGoMCP(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as e:
            if isinstance(e.__cause__, ValidationError):
                raise ToolError(_plain_validation(name, e.__cause__)) from e.__cause__
            raise


mcp = IfGoMCP(name="ifgo", title="IF/GO Conditional Travel", instructions=INSTRUCTIONS, version="0.2.0")
_conn = connect()
seed(_conn, scenario=SCENARIO if SCENARIO in SCENARIOS else "student_demo")
_lock = threading.Lock()  # tools run in worker threads; serialize DB access
log = logging.getLogger("ifgo")


AUDIT_RESULT_CHARS = 4000


def _audit(tool: str, args: dict, result, duration_ms: float) -> None:
    """Append one tool call to audit_log. Best effort: a failed audit write never fails the call."""
    try:
        ok = not (isinstance(result, dict) and "error" in result)
        _conn.execute(
            "INSERT INTO audit_log (tool, args, ok, result, duration_ms) VALUES (?,?,?,?,?)",
            (tool, json.dumps(args, default=str), int(ok),
             json.dumps(result, default=str)[:AUDIT_RESULT_CHARS], round(duration_ms, 1)))
    except Exception:
        log.exception("audit write for %s failed", tool)


def _wrap(fn, *a, **kw):
    """Run one engine call under the lock and record it in audit_log.

    Never raises: errors become {"error": "..."}."""
    # Every tool calls _wrap as its first statement, so the caller's frame holds the tool's
    # name and its arguments by name (callables such as reset's inner helper are left out).
    caller = sys._getframe(1)
    tool = caller.f_code.co_name
    args = {k: v for k, v in caller.f_locals.items() if not callable(v)}
    with _lock:
        start = time.perf_counter()
        try:
            result = fn(_conn, *a, **kw)
        except engine.IfGoError as e:
            result = {"error": str(e)}
        except Exception as e:  # never crash a tool call: report in plain words, keep the server healthy
            log.exception("tool %s failed", getattr(fn, "__name__", fn))
            result = {"error": f"Something went wrong ({type(e).__name__}: {e}). Nothing was charged; "
                               "check the inputs and try again."}
        finally:
            if _conn.in_transaction:  # a failed write must never leave the database locked
                _conn.execute("ROLLBACK")
        _audit(tool, args, result, (time.perf_counter() - start) * 1000)
        return result


# ---------------------------------------------------------------- portfolio
@mcp.tool()
def get_status() -> dict:
    """One-shot overview: every trip, its condition, money committed, budget and pending approvals."""
    return _wrap(engine.status)


@mcp.tool()
def create_trip(title: str, origin: str, destination: str, start_date: str, end_date: str,
                budget_cap: float, priority: int = 3, condition_event: str | None = None,
                condition_description: str | None = None, likelihood: float = 0.5,
                needs_hotel: bool = True, notes: str = "") -> dict:
    """Create a trip for any route (simulated market) and return it with its id, e.g. T-GOA-1.

    Dates are ISO (YYYY-MM-DD). budget_cap in rupees. priority: 1 (nice to have) .. 5 (critical).
    condition_event: a short snake_case key for the uncertain event this trip depends on
    (e.g. 'hackathon_selection'); omit for unconditional trips. likelihood: traveller's
    estimate (0..1) that the event will be confirmed.
    """
    return _wrap(engine.create_trip, title, origin, destination, start_date, end_date, budget_cap,
                 priority, condition_event, condition_description, likelihood, needs_hotel, notes)


@mcp.tool()
def set_event_status(event_key: str, status: Literal["pending", "confirmed", "rejected"]) -> dict:
    """Record news about an uncertain event (e.g. selection confirmed) and re-plan all trips.

    Returns the new verdicts plus which trips changed status."""
    return _wrap(engine.set_event_status, event_key, status)


@mcp.tool()
def update_event_likelihood(event_key: str, description: str, likelihood: float) -> dict:
    """Create a new uncertain event, or update an existing one's estimated likelihood (0..1).

    Returns the event. Trips depend on events through create_trip(condition_event=...)."""
    return _wrap(engine.create_event, event_key, description, likelihood)


@mcp.tool()
def set_total_budget(amount: float) -> dict:
    """Set the total travel budget shared by all trips."""
    return _wrap(engine.set_total_budget, amount)


@mcp.tool()
def evaluate_portfolio() -> dict:
    """Run the multi-scenario decision engine over all trips.

    Per trip it returns a verdict, the reasons, and the recommended itinerary, taking into
    account conditions, priorities, date conflicts, budget, cancellation risk and price trends."""
    return _wrap(engine.evaluate_portfolio)


@mcp.tool()
def explain_trip(trip_id: str) -> dict:
    """Explain a trip: its condition, bookings, ledger entries and the history of decisions with reasons."""
    return _wrap(engine.explain, trip_id)


@mcp.tool()
def detect_conflicts() -> list[dict] | dict:
    """List pairs of active trips whose dates overlap, with which one has priority."""
    return _wrap(engine.detect_conflicts)


# ---------------------------------------------------------------- inventory
@mcp.tool()
def search_inventory(destination: str | None = None, origin: str | None = None, on_date: str | None = None,
                     kind: Literal["flight", "train", "hotel", "activity"] | None = None,
                     refundable_only: bool = False) -> list[dict] | dict:
    """Low-level search of the simulated inventory (flights, trains, hotels, activities), cheapest first.

    Prefer search_flights, search_stays and search_activities: they also fill the simulated market."""
    return _wrap(engine.search_inventory, destination, origin, on_date, kind, refundable_only)


# ---------------------------------------------------------------- execution
@mcp.tool()
def request_booking(trip_id: str, inventory_ids: list[str] | None = None,
                    package: Literal["recommended", "cheapest", "flexible"] = "recommended") -> dict:
    """Prepare a booking. Does NOT charge anything; returns an authorization token and a summary
    that must be shown to the traveller and approved via approve_action."""
    return _wrap(engine.request_booking, trip_id, inventory_ids, package)


@mcp.tool()
def request_cancellation(trip_id: str | None = None, booking_id: str | None = None) -> dict:
    """Prepare cancelling a single booking or a whole trip. Returns refund/fee estimate and an
    authorization token. Nothing changes until approve_action is called."""
    return _wrap(engine.request_cancellation, trip_id, booking_id)


@mcp.tool()
def request_modification(booking_id: str, new_inventory_id: str) -> dict:
    """Prepare swapping a booked item for another (e.g. a different flight). Returns the fee and
    net price difference plus an authorization token."""
    return _wrap(engine.request_modification, booking_id, new_inventory_id)


@mcp.tool()
def approve_action(authorization_token: str) -> dict:
    """Execute a previously requested booking/cancellation/modification.

    ONLY call this after the traveller explicitly approved the summary. The result is verified by
    reading the bookings back from the database and reconciling the ledger."""
    return _wrap(engine.approve_action, authorization_token)


@mcp.tool()
def reject_action(authorization_token: str) -> dict:
    """Discard a pending authorization the traveller declined."""
    return _wrap(engine.reject_action, authorization_token)


@mcp.tool()
def list_pending_approvals() -> list[dict] | dict:
    """List actions waiting for the traveller's approval."""
    return _wrap(engine.list_pending)


# ---------------------------------------------------------------- finance
@mcp.tool()
def get_ledger(trip_id: str | None = None) -> list[dict] | dict:
    """Return the transaction ledger (charges, refunds, fees), optionally for one trip."""
    return _wrap(engine.ledger, trip_id)


@mcp.tool()
def reconcile() -> dict:
    """Check that the ledger matches persisted bookings and report spend per trip vs caps."""
    return _wrap(engine.reconcile)


# ------------------------------------------------------- simulated market
@mcp.tool()
def search_flights(origin: str, destination: str, date: str, include_trains: bool = False) -> list[dict] | dict:
    """Search the simulated market for flights (and trains if include_trains) on one date, any cities.

    Returns options cheapest first: id, carrier, departure time, duration, stops, price (INR),
    refundable, fee_pct, seats."""
    return _wrap(engine.search_flights, origin, destination, date, include_trains)


@mcp.tool()
def search_stays(city: str, check_in: str, check_out: str, min_rating: float | None = None) -> list[dict] | dict:
    """Search the simulated market for hotels in a city for a stay window.

    Returns stays cheapest first: id, name, area, tier, rating, nightly and total price, refundable."""
    return _wrap(engine.search_stays, city, check_in, check_out, min_rating)


@mcp.tool()
def search_activities(city: str, date: str, interest: str | None = None) -> list[dict] | dict:
    """Search the simulated market for activities in a city on a date (interest e.g. beach, food, history).

    Returns activities: id, name, category, start time, duration, price, refundable."""
    return _wrap(engine.search_activities, city, date, interest)


@mcp.tool()
def set_preferences(trip_id: str, refundable_only: bool | None = None,
                    departure_time: Literal["morning", "afternoon", "evening", "any"] | None = None,
                    transport: Literal["flight", "train", "any"] | None = None,
                    min_hotel_rating: float | None = None, max_hotel_per_night: float | None = None,
                    interests: list[str] | None = None) -> dict:
    """Save the traveller's preferences on a trip; only the fields given change. Returns the trip.

    refundable_only, transport and min_hotel_rating filter options; departure_time,
    max_hotel_per_night and interests change the ranking in compare_options."""
    return _wrap(engine.set_preferences, trip_id, refundable_only, departure_time, transport,
                 min_hotel_rating, max_hotel_per_night, interests)


@mcp.tool()
def compare_options(trip_id: str, leg: Literal["outbound", "return", "stay", "activities"], top: int = 3) -> dict:
    """Rank the options for one part of a trip using price, refundability, preferences, seats and budget.

    Returns options with a 0-100 score and short reasons, plus one sentence on why the top one wins."""
    return _wrap(engine.compare_options, trip_id, leg, top)


@mcp.tool()
def book_item(trip_id: str, item_ids: list[str]) -> dict:
    """Prepare booking one or more items (flight, stay, activity) on a trip. Nothing is charged.

    Returns an authorization token and summary; read it out, then approve_action after a clear yes.
    A trip holds one outbound, one return, one stay and any number of different activities."""
    return _wrap(engine.book_item, trip_id, item_ids)


@mcp.tool()
def change_booking(booking_id: str, new_item_id: str) -> dict:
    """Prepare swapping a confirmed booking for another item of the same type. Nothing changes yet.

    Returns a token plus the fee on the old booking and the net difference; approve_action executes it."""
    return _wrap(engine.change_booking, booking_id, new_item_id)


@mcp.tool()
def cancel_booking(booking_id: str | None = None, trip_id: str | None = None) -> dict:
    """Prepare cancelling one booking (booking_id) or every booking of a trip (trip_id). Nothing changes yet.

    Returns a token plus the refund and fees; approve_action executes it."""
    return _wrap(engine.cancel_booking, booking_id, trip_id)


@mcp.tool()
def update_trip(trip_id: str, start_date: str | None = None, end_date: str | None = None,
                origin: str | None = None, destination: str | None = None, budget_cap: float | None = None,
                title: str | None = None, needs_hotel: bool | None = None) -> dict:
    """Change a trip's dates, cities, budget, title or hotel need without starting over.

    Returns the updated trip and each booking that no longer fits, with up to three replacement ids.
    Bookings are never changed silently: use change_booking or cancel_booking next."""
    return _wrap(engine.update_trip, trip_id, start_date, end_date, origin, destination, budget_cap,
                 title, needs_hotel)


@mcp.tool()
def get_trip_summary(trip_id: str) -> dict:
    """Day-by-day itinerary, missing pieces, pending approvals and the money check for one trip.

    The headline is one sentence to read out; money shows charges - refunds + fees = net spent
    against the trip budget, and reconciled confirms the ledger matches the bookings."""
    return _wrap(engine.trip_summary, trip_id)


# ---------------------------------------------------------------- group travel
@mcp.tool()
def add_traveller(trip_id: str, name: str, email: str | None = None, share: float | None = None,
                  refundable_only: bool | None = None,
                  departure_time: Literal["morning", "afternoon", "evening", "any"] | None = None,
                  transport: Literal["flight", "train", "any"] | None = None,
                  min_hotel_rating: float | None = None, max_hotel_per_night: float | None = None,
                  interests: list[str] | None = None) -> dict:
    """Add a traveller to a trip, or update one with the same name, with their own preferences.

    The trip's preferences become the merge of everyone's: refundable if anyone needs it, the
    majority departure time, the strictest hotel rating and nightly cap, everyone's interests.
    share weights split_costs (default 1; 2 = pays double). Returns how_merged sentences to read out."""
    return _wrap(group.add_traveller, trip_id, name, email, share, refundable_only, departure_time,
                 transport, min_hotel_rating, max_hotel_per_night, interests)


@mcp.tool()
def remove_traveller(trip_id: str, name: str) -> dict:
    """Remove a traveller from a trip and re-merge the group's preferences without them."""
    return _wrap(group.remove_traveller, trip_id, name)


@mcp.tool()
def split_costs(trip_id: str, travellers: list[str] | None = None,
                shares: dict[str, float] | None = None) -> dict:
    """Split what the trip really cost (charges - refunds + fees, from the ledger) between people.

    Uses the trip's travellers unless names are given. Even by default; shares weights it, e.g.
    {"Asha": 2, "Ben": 1}. Amounts are in whole paise and always add up exactly to the net spent."""
    return _wrap(group.split_costs, trip_id, travellers, shares)


@mcp.tool()
def email_confirmation(trip_id: str, to: list[str] | None = None) -> dict:
    """Email the trip confirmation: day-by-day itinerary, booking ids, money check and who pays what.

    Sends to the given addresses, or to every traveller with an email. Delivered over SMTP when a
    mail server is configured; otherwise saved in the outbox with status 'simulated'. Confirm the
    recipients with the traveller before calling."""
    return _wrap(group.email_confirmation, trip_id, to)


@mcp.tool()
def list_emails(trip_id: str | None = None) -> list[dict] | dict:
    """The confirmation emails recorded in the outbox (newest first), with their delivery status."""
    return _wrap(group.list_emails, trip_id)


@mcp.tool()
def reset_demo_data(scenario: Literal["empty", "student_demo"] = "empty") -> dict:
    """Start fresh. 'empty' = no trips or bookings (default); 'student_demo' = three sample trips.

    Returns the fresh status."""
    def _reset(conn):
        seed(conn, force=True, scenario=scenario)
        return {"scenario": scenario, **engine.status(conn)}
    return _wrap(_reset)


@mcp.resource("ifgo://status")
def status_resource() -> dict:
    """Current portfolio status."""
    return _wrap(engine.status)


@mcp.prompt()
def plan_my_travel() -> str:
    """Kick off a planning session."""
    return ("Show me the status of all my possible trips, run the decision engine, and tell me "
            "in plain words what I should book now, what to wait on, and why.")


def main() -> None:
    if "--http" in sys.argv:  # plain MCP over HTTP; `python -m ifgo.web` also serves the API and UI
        from .web import main as web_main
        sys.argv = [a for a in sys.argv if a != "--http"]
        web_main()
    else:
        mcp.run()


if __name__ == "__main__":
    main()
