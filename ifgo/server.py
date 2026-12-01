"""IF/GO MCP server: exposes the travel commitment engine as typed MCP tools.

Run:  python -m ifgo.server            (stdio, for Claude Desktop / Claude Code)
      python -m ifgo.server --http     (streamable HTTP on :8000/mcp)
"""
from __future__ import annotations

import sys
import threading
from typing import Literal

from mcp.server.mcpserver import MCPServer

from . import engine
from .db import connect
from .seed import seed

INSTRUCTIONS = """\
You are IF/GO, an autonomous travel-commitment agent. The traveller talks to
you; they never open an app. You manage a PORTFOLIO of possible trips, some
of which depend on uncertain events (selections, approvals, acceptances).

Workflow:
1. Turn natural-language requests into create_trip calls (with a
   condition_event when the trip depends on something uncertain).
2. Call evaluate_portfolio to get a verdict per trip (BOOK_NOW,
   HOLD_REFUNDABLE, WAIT, SKIP_CONFLICT, OVER_BUDGET, CANCEL_RECOMMENDED,
   KEEP). Explain the reasons in plain language.
3. Money-moving actions are two-step: request_booking /
   request_cancellation / request_modification return an authorization
   token and summary. Read the summary to the traveller and ONLY call
   approve_action after they explicitly say yes. Never approve on your own.
4. Only report success when approve_action returns result=SUCCESS (the
   server re-reads the database and reconciles the ledger).
5. When the traveller reports news ("I got selected!"), call
   set_event_status and act on the re-planned portfolio.
"""

mcp = MCPServer(name="ifgo", title="IF/GO Conditional Travel", instructions=INSTRUCTIONS, version="0.1.0")
_conn = connect()
seed(_conn)
_lock = threading.Lock()  # tools run in worker threads; serialize DB access


def _wrap(fn, *a, **kw):
    with _lock:
        try:
            return fn(_conn, *a, **kw)
        except engine.IfGoError as e:
            return {"error": str(e)}


# ---------------------------------------------------------------- portfolio
@mcp.tool()
def get_status() -> dict:
    """One-shot overview: every trip, its condition, money committed, budget and pending approvals."""
    return _wrap(engine.status)


@mcp.tool()
def create_trip(title: str, origin: str, destination: str, start_date: str, end_date: str,
                budget_cap: float, priority: int, condition_event: str | None = None,
                condition_description: str | None = None, likelihood: float = 0.5,
                needs_hotel: bool = True, notes: str = "") -> dict:
    """Register a travel intention.

    Dates are ISO (YYYY-MM-DD). priority: 1 (nice to have) .. 5 (critical).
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
    """Create an event or update the traveller's estimated likelihood (0..1) that it happens."""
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
                     kind: Literal["flight", "train", "hotel"] | None = None,
                     refundable_only: bool = False) -> list[dict] | dict:
    """Search the (simulated) provider inventory for flights, trains and hotels, cheapest first."""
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


@mcp.tool()
def reset_demo() -> dict:
    """Reset the database to the demo scenario (three trips, two pending events)."""
    with _lock:
        seed(_conn, force=True)
        return engine.status(_conn)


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
    if "--http" in sys.argv:
        mcp.run(transport="streamable-http")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
