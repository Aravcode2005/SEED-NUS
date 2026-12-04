"""IF/GO core: conditional commitments, scenario decisions, execution, ledger.

Nothing in this module knows about MCP. The MCP server in ``server.py`` is a
thin typed wrapper, so the same logic can be tested and demoed directly.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from .db import row, rows

ACTIVE = ("waiting", "eligible", "booked")


class IfGoError(Exception):
    """A user-facing error (bad id, unauthorised action, sold out...)."""


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _d(s: str) -> date:
    return date.fromisoformat(s)


def _money(x: float) -> float:
    return round(float(x), 2)


def _tx(conn: sqlite3.Connection):
    """Context manager for an atomic write transaction."""
    class _T:
        def __enter__(self):
            conn.execute("BEGIN IMMEDIATE")

        def __exit__(self, exc_type, *_):
            conn.execute("ROLLBACK" if exc_type else "COMMIT")
            return False
    return _T()


def total_budget(conn) -> float:
    r = conn.execute("SELECT value FROM settings WHERE key='total_budget'").fetchone()
    return float(r[0]) if r else 0.0


def set_total_budget(conn, amount: float) -> dict:
    if amount <= 0:
        raise IfGoError("Budget must be positive.")
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('total_budget', ?)", (str(amount),))
    return budget_summary(conn)


def net_spent(conn) -> float:
    return _money(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ledger").fetchone()[0])


def budget_summary(conn) -> dict:
    total, spent = total_budget(conn), net_spent(conn)
    return {"total_budget": total, "net_spent": spent, "remaining": _money(total - spent)}


def get_trip(conn, trip_id: str) -> dict:
    t = row(conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)))
    if not t:
        raise IfGoError(f"No trip with id {trip_id!r}.")
    return t


def get_event(conn, key: str | None) -> dict | None:
    if not key:
        return None
    return row(conn.execute("SELECT * FROM events WHERE key=?", (key,)))


def overlaps(a: dict, b: dict) -> bool:
    return _d(a["start_date"]) <= _d(b["end_date"]) and _d(b["start_date"]) <= _d(a["end_date"])


# --------------------------------------------------------------------------
# 1. Conditional commitment engine
# --------------------------------------------------------------------------

def create_event(conn, key: str, description: str, likelihood: float = 0.5) -> dict:
    if not 0 <= likelihood <= 1:
        raise IfGoError("likelihood must be between 0 and 1.")
    conn.execute(
        "INSERT INTO events (key, description, likelihood) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET description=excluded.description, likelihood=excluded.likelihood",
        (key, description, likelihood))
    return get_event(conn, key)


def create_trip(conn, title: str, origin: str, destination: str, start_date: str, end_date: str,
                budget_cap: float, priority: int, condition_event: str | None = None,
                condition_description: str | None = None, likelihood: float = 0.5,
                needs_hotel: bool = True, notes: str = "") -> dict:
    if _d(end_date) < _d(start_date):
        raise IfGoError("end_date is before start_date.")
    if not 1 <= priority <= 5:
        raise IfGoError("priority must be 1 (low) .. 5 (critical).")
    if condition_event and not get_event(conn, condition_event):
        create_event(conn, condition_event, condition_description or condition_event, likelihood)
    n = conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0] + 1
    trip_id = f"T-{destination[:3].upper()}-{n}"
    status = "eligible" if not condition_event or get_event(conn, condition_event)["status"] == "confirmed" else "waiting"
    conn.execute(
        "INSERT INTO trips (id,title,origin,destination,start_date,end_date,budget_cap,priority,"
        "condition_event,needs_hotel,status,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (trip_id, title, origin.title(), destination.title(), start_date, end_date, budget_cap,
         priority, condition_event, int(needs_hotel), status, notes))
    return get_trip(conn, trip_id)


def set_event_status(conn, key: str, status: str) -> dict:
    """Simulate an external confirmation/rejection and re-plan the portfolio."""
    if status not in ("pending", "confirmed", "rejected"):
        raise IfGoError("status must be pending, confirmed or rejected.")
    if not get_event(conn, key):
        raise IfGoError(f"No event {key!r}.")
    before = {t["id"]: t["status"] for t in rows(conn.execute("SELECT id,status FROM trips"))}
    conn.execute("UPDATE events SET status=?, updated_at=datetime('now') WHERE key=?", (status, key))
    report = evaluate_portfolio(conn)
    report["status_changes"] = [
        {"trip_id": t["trip_id"], "from": before.get(t["trip_id"]), "to": t["status"]}
        for t in report["trips"] if before.get(t["trip_id"]) != t["status"]]
    report["event"] = get_event(conn, key)
    return report


def _refresh_statuses(conn) -> None:
    """Move trips between waiting/eligible/dropped based on their condition."""
    for t in rows(conn.execute("SELECT * FROM trips WHERE status IN ('waiting','eligible')")):
        ev = get_event(conn, t["condition_event"])
        new = t["status"]
        if ev is None or ev["status"] == "confirmed":
            new = "eligible"
        elif ev["status"] == "rejected":
            new = "dropped"
        elif ev["status"] == "pending":
            new = "waiting"
        if new != t["status"]:
            conn.execute("UPDATE trips SET status=? WHERE id=?", (new, t["id"]))


# --------------------------------------------------------------------------
# inventory / packages
# --------------------------------------------------------------------------

def search_inventory(conn, destination: str | None = None, origin: str | None = None,
                     on_date: str | None = None, kind: str | None = None,
                     refundable_only: bool = False) -> list[dict]:
    q, args = "SELECT * FROM inventory WHERE seats > 0", []
    if destination:
        q += " AND lower(destination)=lower(?)"; args.append(destination)
    if origin:
        q += " AND lower(origin)=lower(?)"; args.append(origin)
    if on_date:
        q += " AND depart_date=?"; args.append(on_date)
    if kind:
        q += " AND kind=?"; args.append(kind)
    if refundable_only:
        q += " AND refundable=1"
    return rows(conn.execute(q + " ORDER BY price", args))


def _candidates(conn, trip: dict, refundable_only: bool) -> dict[str, list[dict]]:
    start, end = _d(trip["start_date"]), _d(trip["end_date"])
    ref = " AND refundable=1" if refundable_only else ""
    out = rows(conn.execute(
        "SELECT * FROM inventory WHERE kind IN ('flight','train') AND seats>0 AND lower(origin)=lower(?) "
        "AND lower(destination)=lower(?) AND depart_date BETWEEN ? AND ?" + ref + " ORDER BY price",
        (trip["origin"], trip["destination"], str(start - timedelta(days=1)), str(start))))
    ret = rows(conn.execute(
        "SELECT * FROM inventory WHERE kind IN ('flight','train') AND seats>0 AND lower(origin)=lower(?) "
        "AND lower(destination)=lower(?) AND depart_date=?" + ref + " ORDER BY price",
        (trip["destination"], trip["origin"], str(end))))
    hotel = []
    if trip["needs_hotel"]:
        hotel = rows(conn.execute(
            "SELECT * FROM inventory WHERE kind='hotel' AND seats>0 AND lower(destination)=lower(?) "
            "AND depart_date<=? AND arrive_date>=?" + ref + " ORDER BY price",
            (trip["destination"], str(start), str(end))))
    return {"outbound": out, "return": ret, "hotel": hotel}


@dataclass
class Package:
    label: str
    items: list[dict] = field(default_factory=list)

    @property
    def total(self) -> float:
        return _money(sum(i["price"] for i in self.items))

    @property
    def fully_refundable(self) -> bool:
        return all(i["refundable"] for i in self.items)

    @property
    def cancel_cost(self) -> float:
        return _money(sum(i["price"] * i["cancel_fee_pct"] / 100 for i in self.items))

    @property
    def expected_rise(self) -> float:
        return _money(sum(i["price"] * i["price_trend"] / 100 for i in self.items))

    def as_dict(self) -> dict:
        return {
            "label": self.label, "total": self.total, "fully_refundable": self.fully_refundable,
            "cancellation_cost_if_cancelled": self.cancel_cost,
            "expected_price_rise_if_waiting": self.expected_rise,
            "items": [{k: i[k] for k in ("id", "kind", "provider", "origin", "destination",
                                          "depart_date", "price", "refundable", "cancel_fee_pct", "seats")}
                      for i in self.items],
        }


def build_packages(conn, trip: dict) -> dict[str, Package | None]:
    """Cheapest package and fully-refundable ('flexible') package for a trip."""
    result: dict[str, Package | None] = {}
    for label, ref_only in (("cheapest", False), ("flexible", True)):
        c = _candidates(conn, trip, ref_only)
        legs = ["outbound", "return"] + (["hotel"] if trip["needs_hotel"] else [])
        if any(not c[leg] for leg in legs):
            result[label] = None
        else:
            result[label] = Package(label, [c[leg][0] for leg in legs])
    return result


# --------------------------------------------------------------------------
# 2. Multi-scenario decision engine
# --------------------------------------------------------------------------

def _active_trips(conn) -> list[dict]:
    return rows(conn.execute(
        "SELECT * FROM trips WHERE status IN ('waiting','eligible','booked') ORDER BY priority DESC, start_date"))


def detect_conflicts(conn) -> list[dict]:
    trips = _active_trips(conn)
    out = []
    for i, a in enumerate(trips):
        for b in trips[i + 1:]:
            if overlaps(a, b):
                hi, lo = (a, b) if a["priority"] >= b["priority"] else (b, a)
                out.append({"higher_priority": hi["id"], "lower_priority": lo["id"],
                            "dates": f"{hi['start_date']}..{hi['end_date']} vs {lo['start_date']}..{lo['end_date']}"})
    return out


def _booked_cost(conn, trip_id: str) -> float:
    return _money(conn.execute(
        "SELECT COALESCE(SUM(price_paid),0) FROM bookings WHERE trip_id=? AND status='confirmed'",
        (trip_id,)).fetchone()[0])


def _cancel_refund_estimate(conn, trip_id: str) -> tuple[float, float]:
    fee = refund = 0.0
    for b in rows(conn.execute(
            "SELECT b.price_paid, i.cancel_fee_pct FROM bookings b JOIN inventory i ON i.id=b.inventory_id "
            "WHERE b.trip_id=? AND b.status='confirmed'", (trip_id,))):
        f = b["price_paid"] * b["cancel_fee_pct"] / 100
        fee += f
        refund += b["price_paid"] - f
    return _money(refund), _money(fee)


def evaluate_trip(conn, trip: dict, trips: list[dict], reserved: float, freed: float = 0.0) -> dict:
    """Return a verdict for one trip. ``reserved`` = money earmarked for
    higher-priority trips that are not booked yet; ``freed`` = refunds expected
    from bookings the engine recommends cancelling."""
    reasons: list[str] = []
    ev = get_event(conn, trip["condition_event"])
    pk = build_packages(conn, trip)
    cheapest, flexible = pk["cheapest"], pk["flexible"]
    budget = budget_summary(conn)
    rivals = [u for u in trips if u["id"] != trip["id"] and overlaps(trip, u)]
    stronger = [u for u in rivals if u["priority"] > trip["priority"]]
    stronger_live = [u for u in stronger if u["status"] in ("eligible", "booked")]
    stronger_pending = [u for u in stronger if u["status"] == "waiting"]

    def verdict(v: str, package: Package | None = None, **extra) -> dict:
        return {"trip_id": trip["id"], "title": trip["title"], "status": trip["status"],
                "priority": trip["priority"], "condition": ev and {k: ev[k] for k in ("key", "status", "likelihood")},
                "verdict": v, "reasons": reasons,
                "recommended_package": package.as_dict() if package else None, **extra}

    # ---- trips already booked: keep, or advise cancelling ---------------
    if trip["status"] == "booked":
        refund, fee = _cancel_refund_estimate(conn, trip["id"])
        if ev and ev["status"] == "rejected":
            reasons.append(f"Condition '{ev['description']}' was rejected, so this trip will not happen.")
            reasons.append(f"Cancelling now returns {refund:.0f} (fee {fee:.0f}).")
            return verdict("CANCEL_RECOMMENDED", refund_estimate=refund, fee_estimate=fee)
        if stronger_live:
            names = ", ".join(u["title"] for u in stronger_live)
            reasons.append(f"Overlaps higher-priority trip(s) now going ahead: {names}.")
            reasons.append(f"Cancelling returns {refund:.0f} (fee {fee:.0f}) and frees the dates.")
            return verdict("CANCEL_RECOMMENDED", refund_estimate=refund, fee_estimate=fee)
        if stronger_pending:
            reasons.append("Overlaps a higher-priority trip that is still pending; keep for now and "
                           "re-evaluate when that event resolves.")
        reasons.append(f"Booked for {_booked_cost(conn, trip['id']):.0f}; nothing requires a change.")
        return verdict("KEEP")

    # ---- unbooked trips --------------------------------------------------
    if stronger_live:
        names = ", ".join(u["title"] for u in stronger_live)
        reasons.append(f"Dates clash with higher-priority trip(s) that are going ahead: {names}.")
        reasons.append("Booking this would mean missing a more important commitment.")
        return verdict("SKIP_CONFLICT")

    if cheapest is None:
        reasons.append("No complete itinerary (outbound + return + hotel) is available in inventory.")
        return verdict("NO_AVAILABILITY")

    available = budget["remaining"] - reserved + freed
    limit = min(trip["budget_cap"], available)
    if freed:
        reasons.append(f"Counting {freed:.0f} that comes back from the recommended cancellation(s).")
    if cheapest.total > limit:
        reasons.append(f"Cheapest itinerary costs {cheapest.total:.0f} but only {limit:.0f} is available "
                       f"(trip cap {trip['budget_cap']:.0f}, portfolio remaining {budget['remaining']:.0f}, "
                       f"{reserved:.0f} reserved for higher-priority trips).")
        return verdict("OVER_BUDGET", cheapest)

    low_seats = [i for i in cheapest.items if i["seats"] <= 4]
    if trip["status"] == "eligible":
        reasons.append("Condition satisfied." if ev else "Unconditional trip.")
        reasons.append(f"Cheapest itinerary {cheapest.total:.0f} fits the limit of {limit:.0f}.")
        if low_seats:
            reasons.append("Low availability on " + ", ".join(i["id"] for i in low_seats) + ": book soon.")
        reasons.append(f"Waiting would likely add about {cheapest.expected_rise:.0f}.")
        if stronger_pending:
            # Prefer refundable if a stronger trip could still take these dates.
            if flexible and flexible.total <= limit:
                reasons.append("A higher-priority overlapping trip is still pending, so choose the fully "
                               "refundable itinerary to keep the option to cancel.")
                return verdict("BOOK_NOW", flexible)
        return verdict("BOOK_NOW", cheapest)

    # waiting on a condition: expected-cost comparison
    p = ev["likelihood"] if ev else 1.0
    wait_loss = p * cheapest.expected_rise
    reasons.append(f"Condition '{ev['description']}' is pending (estimated likelihood {p:.0%}).")
    if stronger_pending:
        names = ", ".join(u["title"] for u in stronger_pending)
        reasons.append(f"Also overlaps higher-priority pending trip(s): {names}. Do not commit money yet.")
        return verdict("WAIT", None, expected_loss_wait=_money(wait_loss))
    if flexible and flexible.total <= limit:
        premium = flexible.total - cheapest.total
        hold_loss = (1 - p) * flexible.cancel_cost + p * premium
        reasons.append(f"Booking the refundable itinerary now: expected cost of being wrong "
                       f"{hold_loss:.0f} (cancellation fees x {1 - p:.0%} + refundable premium {premium:.0f} x {p:.0%}).")
        reasons.append(f"Waiting for the decision: expected price rise {wait_loss:.0f} "
                       f"({cheapest.expected_rise:.0f} x {p:.0%}).")
        if low_seats:
            reasons.append("Seats are scarce, which makes waiting riskier.")
            wait_loss *= 1.25
        if hold_loss < wait_loss:
            reasons.append("Holding a refundable booking is cheaper in expectation.")
            return verdict("HOLD_REFUNDABLE", flexible, expected_loss_hold=_money(hold_loss),
                           expected_loss_wait=_money(wait_loss))
        reasons.append("Waiting is cheaper in expectation.")
        return verdict("WAIT", cheapest, expected_loss_hold=_money(hold_loss),
                       expected_loss_wait=_money(wait_loss))
    reasons.append("No fully refundable itinerary fits the budget, so waiting avoids losing money "
                   f"if the condition fails (expected price rise only {wait_loss:.0f}).")
    return verdict("WAIT", cheapest, expected_loss_wait=_money(wait_loss))


def evaluate_portfolio(conn, log: bool = True) -> dict:
    """Re-plan every active trip, highest priority first."""
    _refresh_statuses(conn)
    trips = _active_trips(conn)
    # Pass 1: booked trips (keep or cancel). Refunds from cancellations are
    # money the unbooked trips can use.
    verdicts: dict[str, dict] = {}
    freed = 0.0
    for t in trips:
        if t["status"] == "booked":
            r = verdicts[t["id"]] = evaluate_trip(conn, t, trips, 0.0)
            if r["verdict"] == "CANCEL_RECOMMENDED":
                freed += r["refund_estimate"]
    # Pass 2: unbooked trips, highest priority first, earmarking money as we go.
    reserved = 0.0
    for t in trips:
        if t["status"] == "booked":
            continue
        r = verdicts[t["id"]] = evaluate_trip(conn, t, trips, reserved, freed)
        if r["verdict"] in ("BOOK_NOW", "HOLD_REFUNDABLE") and r["recommended_package"]:
            reserved += r["recommended_package"]["total"]
    results = [verdicts[t["id"]] for t in trips]
    if log:
        for r in results:
            conn.execute("INSERT INTO decisions (trip_id, verdict, reasons) VALUES (?,?,?)",
                         (r["trip_id"], r["verdict"], json.dumps(r["reasons"])))
    for t in rows(conn.execute("SELECT * FROM trips WHERE status IN ('cancelled','dropped')")):
        results.append({"trip_id": t["id"], "title": t["title"], "status": t["status"],
                        "priority": t["priority"], "verdict": "CLOSED", "reasons": []})
    return {"budget": budget_summary(conn), "conflicts": detect_conflicts(conn), "trips": results}


def explain(conn, trip_id: str, limit: int = 5) -> dict:
    t = get_trip(conn, trip_id)
    hist = rows(conn.execute(
        "SELECT ts, verdict, reasons FROM decisions WHERE trip_id=? ORDER BY id DESC LIMIT ?", (trip_id, limit)))
    for h in hist:
        h["reasons"] = json.loads(h["reasons"])
    return {"trip": t, "condition": get_event(conn, t["condition_event"]),
            "bookings": rows(conn.execute("SELECT * FROM bookings WHERE trip_id=?", (trip_id,))),
            "ledger": rows(conn.execute("SELECT * FROM ledger WHERE trip_id=? ORDER BY id", (trip_id,))),
            "decision_history": hist}


# --------------------------------------------------------------------------
# 3. Execution with explicit authorization + read-back verification
# --------------------------------------------------------------------------

def _new_auth(conn, action: str, payload: dict, summary: str, amount: float) -> dict:
    token = "AUTH-" + secrets.token_hex(3).upper()
    conn.execute("INSERT INTO authorizations (token, action, payload, summary, amount) VALUES (?,?,?,?,?)",
                 (token, action, json.dumps(payload), summary, _money(amount)))
    return {"authorization_token": token, "action": action, "summary": summary, "amount": _money(amount),
            "next_step": "Ask the traveller to approve, then call approve_action with this token."}


def _inv(conn, inv_id: str) -> dict:
    i = row(conn.execute("SELECT * FROM inventory WHERE id=?", (inv_id,)))
    if not i:
        raise IfGoError(f"No inventory item {inv_id!r}.")
    return i


def request_booking(conn, trip_id: str, inventory_ids: list[str] | None = None,
                    package: str = "recommended") -> dict:
    t = get_trip(conn, trip_id)
    if t["status"] not in ("eligible", "waiting"):
        raise IfGoError(f"Trip {trip_id} is {t['status']}; it cannot be booked.")
    if inventory_ids:
        items = [_inv(conn, i) for i in inventory_ids]
    else:
        pk = build_packages(conn, t)
        if package == "recommended":
            ev = evaluate_portfolio(conn, log=False)
            rec = next(r for r in ev["trips"] if r["trip_id"] == trip_id)
            if not rec.get("recommended_package"):
                raise IfGoError(f"No package recommended for {trip_id} (verdict {rec['verdict']}): "
                                + " ".join(rec["reasons"]))
            items = [_inv(conn, i["id"]) for i in rec["recommended_package"]["items"]]
        elif pk.get(package):
            items = pk[package].items
        else:
            raise IfGoError(f"No {package!r} package available for {trip_id}.")
    for i in items:
        if i["seats"] <= 0:
            raise IfGoError(f"{i['id']} is sold out.")
    total = sum(i["price"] for i in items)
    remaining = budget_summary(conn)["remaining"]
    warn = "" if total <= remaining else f" WARNING: exceeds remaining budget {remaining:.0f}."
    if t["status"] == "waiting":
        warn += " NOTE: the trip's condition is still pending."
    lines = "; ".join(f"{i['id']} {i['provider']} {i['kind']} {i['depart_date']} = {i['price']:.0f}"
                      f"{'' if i['refundable'] else ' (non-refundable)'}" for i in items)
    return _new_auth(conn, "book", {"trip_id": trip_id, "inventory_ids": [i["id"] for i in items]},
                     f"Book {t['title']}: {lines}. Total {total:.0f}.{warn}", total)


def request_cancellation(conn, trip_id: str | None = None, booking_id: str | None = None) -> dict:
    if booking_id:
        b = row(conn.execute("SELECT * FROM bookings WHERE id=? AND status='confirmed'", (booking_id,)))
        if not b:
            raise IfGoError(f"No confirmed booking {booking_id!r}.")
        bookings, trip_id = [b], b["trip_id"]
    elif trip_id:
        get_trip(conn, trip_id)
        bookings = rows(conn.execute("SELECT * FROM bookings WHERE trip_id=? AND status='confirmed'", (trip_id,)))
    else:
        raise IfGoError("Give a trip_id or booking_id.")
    refund = fee = 0.0
    for b in bookings:
        f = b["price_paid"] * _inv(conn, b["inventory_id"])["cancel_fee_pct"] / 100
        fee += f
        refund += b["price_paid"] - f
    t = get_trip(conn, trip_id)
    what = f"booking {booking_id}" if booking_id else f"all {len(bookings)} booking(s) of {t['title']}"
    return _new_auth(conn, "cancel", {"trip_id": trip_id, "booking_ids": [b["id"] for b in bookings],
                                      "whole_trip": booking_id is None},
                     f"Cancel {what}. Refund {refund:.0f}, cancellation fees {fee:.0f}.", -refund)


def request_modification(conn, booking_id: str, new_inventory_id: str) -> dict:
    b = row(conn.execute("SELECT * FROM bookings WHERE id=? AND status='confirmed'", (booking_id,)))
    if not b:
        raise IfGoError(f"No confirmed booking {booking_id!r}.")
    old, new = _inv(conn, b["inventory_id"]), _inv(conn, new_inventory_id)
    if old["id"] == new["id"]:
        raise IfGoError("That is the item already booked.")
    if old["kind"] == "hotel" and new["kind"] != "hotel" or old["kind"] != "hotel" and new["kind"] == "hotel":
        raise IfGoError("Can only swap a hotel for a hotel, or transport for transport.")
    if new["seats"] <= 0:
        raise IfGoError(f"{new['id']} is sold out.")
    fee = b["price_paid"] * old["cancel_fee_pct"] / 100
    delta = new["price"] - (b["price_paid"] - fee)
    return _new_auth(conn, "modify", {"booking_id": booking_id, "new_inventory_id": new_inventory_id},
                     f"Replace {old['id']} ({b['price_paid']:.0f}) with {new['id']} {new['provider']} "
                     f"{new['depart_date']} ({new['price']:.0f}). Fee on old booking {fee:.0f}; "
                     f"net {'charge' if delta >= 0 else 'refund'} {abs(delta):.0f}.", delta)


def reject_action(conn, token: str) -> dict:
    a = row(conn.execute("SELECT * FROM authorizations WHERE token=?", (token,)))
    if not a or a["status"] != "pending":
        raise IfGoError(f"No pending authorization {token!r}.")
    conn.execute("UPDATE authorizations SET status='rejected' WHERE token=?", (token,))
    return {"token": token, "status": "rejected", "summary": a["summary"]}


def list_pending(conn) -> list[dict]:
    return rows(conn.execute("SELECT token, action, summary, amount, created_at FROM authorizations "
                             "WHERE status='pending' ORDER BY created_at"))


def _new_booking_id(conn) -> str:
    n = conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] + 1
    return f"BK-{n:04d}"


def _execute_book(conn, p: dict) -> list[str]:
    already = conn.execute("SELECT COUNT(*) FROM bookings WHERE trip_id=? AND status='confirmed'",
                           (p["trip_id"],)).fetchone()[0]
    if already > 0:
        raise IfGoError(f"Trip {p['trip_id']} is already booked. Nothing was charged.")
    ids = []
    for inv_id in p["inventory_ids"]:
        i = _inv(conn, inv_id)
        if i["seats"] <= 0:
            raise IfGoError(f"{inv_id} sold out before approval; nothing was charged.")
        bid = _new_booking_id(conn)
        conn.execute("UPDATE inventory SET seats=seats-1 WHERE id=?", (inv_id,))
        conn.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status) VALUES (?,?,?,?, 'confirmed')",
                     (bid, p["trip_id"], inv_id, i["price"]))
        conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'charge', ?, ?)",
                     (p["trip_id"], bid, i["price"], f"{i['provider']} {i['kind']} {inv_id}"))
        ids.append(bid)
    conn.execute("UPDATE trips SET status='booked' WHERE id=?", (p["trip_id"],))
    return ids


def _cancel_one(conn, b: dict, new_status: str = "cancelled") -> None:
    i = _inv(conn, b["inventory_id"])
    fee = _money(b["price_paid"] * i["cancel_fee_pct"] / 100)
    conn.execute("UPDATE bookings SET status=?, refund=?, fee=?, updated_at=datetime('now') WHERE id=?",
                 (new_status, _money(b["price_paid"] - fee), fee, b["id"]))
    conn.execute("UPDATE inventory SET seats=seats+1 WHERE id=?", (i["id"],))
    conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'refund', ?, ?)",
                 (b["trip_id"], b["id"], -b["price_paid"], f"reverse {i['id']}"))
    if fee:
        conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'fee', ?, ?)",
                     (b["trip_id"], b["id"], fee, f"cancellation fee {i['cancel_fee_pct']:.0f}% on {i['id']}"))


def _execute_cancel(conn, p: dict) -> list[str]:
    for bid in p["booking_ids"]:
        b = row(conn.execute("SELECT * FROM bookings WHERE id=?", (bid,)))
        if not b or b["status"] != "confirmed":
            raise IfGoError(f"Booking {bid} is no longer confirmed.")
        _cancel_one(conn, b)
    left = conn.execute("SELECT COUNT(*) FROM bookings WHERE trip_id=? AND status='confirmed'",
                        (p["trip_id"],)).fetchone()[0]
    if p["whole_trip"]:
        conn.execute("UPDATE trips SET status='cancelled' WHERE id=?", (p["trip_id"],))
    elif not left:
        conn.execute("UPDATE trips SET status='waiting' WHERE id=?", (p["trip_id"],))
        _refresh_statuses(conn)
    return p["booking_ids"]


def _execute_modify(conn, p: dict) -> list[str]:
    b = row(conn.execute("SELECT * FROM bookings WHERE id=?", (p["booking_id"],)))
    if not b or b["status"] != "confirmed":
        raise IfGoError(f"Booking {p['booking_id']} is no longer confirmed.")
    new = _inv(conn, p["new_inventory_id"])
    if new["seats"] <= 0:
        raise IfGoError(f"{new['id']} sold out before approval; nothing changed.")
    _cancel_one(conn, b, "replaced")
    nid = _new_booking_id(conn)
    conn.execute("UPDATE inventory SET seats=seats-1 WHERE id=?", (new["id"],))
    conn.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status) VALUES (?,?,?,?, 'confirmed')",
                 (nid, b["trip_id"], new["id"], new["price"]))
    conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'charge', ?, ?)",
                 (b["trip_id"], nid, new["price"], f"{new['provider']} {new['kind']} {new['id']} (replaces {b['id']})"))
    return [b["id"], nid]


def _verify(conn, action: str, p: dict, touched: list[str]) -> dict:
    """Read the persisted records back and confirm they match the intent."""
    got = rows(conn.execute(f"SELECT * FROM bookings WHERE id IN ({','.join('?' * len(touched))})", touched))
    by_id = {b["id"]: b for b in got}
    problems = []
    if action == "book":
        for bid, inv in zip(touched, p["inventory_ids"]):
            b = by_id.get(bid)
            if not b or b["status"] != "confirmed" or b["inventory_id"] != inv:
                problems.append(f"{bid} not persisted as confirmed for {inv}")
    elif action == "cancel":
        for bid in touched:
            if by_id.get(bid, {}).get("status") != "cancelled":
                problems.append(f"{bid} not cancelled")
    elif action == "modify":
        old, new = touched
        if by_id.get(old, {}).get("status") != "replaced":
            problems.append(f"{old} not marked replaced")
        if by_id.get(new, {}).get("status") != "confirmed":
            problems.append(f"{new} not confirmed")
    recon = reconcile(conn)
    if not recon["balanced"]:
        problems.append("ledger does not reconcile with bookings")
    return {"verified": not problems, "problems": problems, "bookings": got, "reconciliation": recon}


def approve_action(conn, token: str) -> dict:
    try:
        with _tx(conn):
            a = row(conn.execute("SELECT * FROM authorizations WHERE token=?", (token,)))
            if not a or a["status"] != "pending":
                raise IfGoError(f"No pending authorization {token!r}. Request the action again.")
            p = json.loads(a["payload"])
            run = {"book": _execute_book, "cancel": _execute_cancel, "modify": _execute_modify}[a["action"]]
            touched = run(conn, p)
            conn.execute("UPDATE authorizations SET status='approved' WHERE token=?", (token,))
    except IfGoError:
        conn.execute("UPDATE authorizations SET status='rejected' WHERE token=? AND status='pending'", (token,))
        raise
    check = _verify(conn, a["action"], p, touched)
    return {"token": token, "action": a["action"], "summary": a["summary"],
            "result": "SUCCESS" if check["verified"] else "FAILED_VERIFICATION",
            **check, "budget": budget_summary(conn)}


# --------------------------------------------------------------------------
# 4. Financial reconciliation
# --------------------------------------------------------------------------

def reconcile(conn) -> dict:
    ledger_total = net_spent(conn)
    active = _money(conn.execute(
        "SELECT COALESCE(SUM(price_paid),0) FROM bookings WHERE status='confirmed'").fetchone()[0])
    fees = _money(conn.execute(
        "SELECT COALESCE(SUM(fee),0) FROM bookings WHERE status IN ('cancelled','replaced')").fetchone()[0])
    expected = _money(active + fees)
    per_trip = rows(conn.execute(
        "SELECT t.id AS trip_id, t.title, t.status, t.budget_cap, "
        "COALESCE((SELECT SUM(amount) FROM ledger l WHERE l.trip_id=t.id),0) AS net_spent "
        "FROM trips t ORDER BY t.start_date"))
    for t in per_trip:
        t["net_spent"] = _money(t["net_spent"])
        t["within_cap"] = t["net_spent"] <= t["budget_cap"]
    return {"balanced": abs(ledger_total - expected) < 0.01, "ledger_net": ledger_total,
            "active_bookings_value": active, "fees_lost": fees, **budget_summary(conn), "per_trip": per_trip}


def ledger(conn, trip_id: str | None = None) -> list[dict]:
    if trip_id:
        return rows(conn.execute("SELECT * FROM ledger WHERE trip_id=? ORDER BY id", (trip_id,)))
    return rows(conn.execute("SELECT * FROM ledger ORDER BY id"))


def status(conn) -> dict:
    """Compact one-shot overview, good for a voice/chat answer."""
    trips = rows(conn.execute("SELECT id,title,status,priority,start_date,end_date,condition_event FROM trips "
                              "ORDER BY start_date"))
    for t in trips:
        t["booked_value"] = _booked_cost(conn, t["id"])
        ev = get_event(conn, t["condition_event"])
        t["condition_status"] = ev["status"] if ev else "none"
    return {"trips": trips, "budget": budget_summary(conn), "pending_approvals": list_pending(conn),
            "events": rows(conn.execute("SELECT key, description, status, likelihood FROM events"))}