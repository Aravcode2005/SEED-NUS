"""IF/GO core: conditional commitments, scenario decisions, execution, ledger.

Nothing in this module knows about MCP. The MCP server in ``server.py`` is a
thin typed wrapper, so the same logic can be tested and demoed directly.
"""
from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import market
from .db import row, rows

ACTIVE = ("waiting", "eligible", "booked")


class IfGoError(Exception):
    """A user-facing error (bad id, unauthorised action, sold out...)."""


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

MIN_DATE, MAX_DATE = date(2000, 1, 1), date(2099, 12, 31)


def _d(s: str) -> date:
    try:
        return date.fromisoformat(str(s).strip())
    except (TypeError, ValueError):
        raise IfGoError(f"Invalid input: date {s!r} must be a real date written YYYY-MM-DD, e.g. 2026-12-20.") from None


def _iso(s: str) -> str:
    """A date the user typed: real, and in the supported range (stored dates may run a day past it)."""
    d = _d(s)
    if not MIN_DATE <= d <= MAX_DATE:
        raise IfGoError(f"Invalid input: date {s!r} is outside the supported range 2000-01-01 to 2099-12-31.")
    return str(d)


def _inr(x: float) -> str:
    """Rupee amount for speech and summaries: 31450 -> '₹31,450'."""
    x = _money(x)
    sign = "-" if x < 0 else ""
    x = abs(x)
    whole = f"{x:,.0f}" if abs(x - round(x)) < 0.005 else f"{x:,.2f}"
    return f"{sign}₹{whole}"


def _details(item: dict) -> dict:
    try:
        d = json.loads(item.get("details") or "{}")
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}  # '[]' or 'null' in hand-edited data: treat as no details


def _money(x: float) -> float:
    return round(float(x), 2)


MAX_AMOUNT = 1e9  # ₹100 crore: far above any trip, far below float trouble


def _amount(x, what: str) -> float:
    """A positive, finite rupee amount, or a plain error (rejects NaN, inf, text, 1e308)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise IfGoError(f"{what} must be a positive amount in rupees.") from None
    if not math.isfinite(v) or v <= 0:
        raise IfGoError(f"{what} must be a positive amount in rupees.")
    if v > MAX_AMOUNT:
        raise IfGoError(f"{what} is too large; the most IF/GO accepts is ₹100 crore.")
    return v


def _tx(conn: sqlite3.Connection):
    """Context manager for an atomic write transaction. Nests: inside an open
    transaction it uses a savepoint, so an inner failure undoes only its own writes."""
    class _T:
        def __enter__(self):
            self.nested = conn.in_transaction
            conn.execute("SAVEPOINT ifgo_tx" if self.nested else "BEGIN IMMEDIATE")

        def __exit__(self, exc_type, *_):
            if self.nested:
                if exc_type:
                    conn.execute("ROLLBACK TO ifgo_tx")
                conn.execute("RELEASE ifgo_tx")
            else:
                conn.execute("ROLLBACK" if exc_type else "COMMIT")
            return False
    return _T()


def total_budget(conn) -> float:
    r = conn.execute("SELECT value FROM settings WHERE key='total_budget'").fetchone()
    return float(r[0]) if r else 0.0


def budget_mode(conn) -> str:
    r = conn.execute("SELECT value FROM settings WHERE key='budget_mode'").fetchone()
    return r[0] if r else "manual"


def set_total_budget(conn, amount: float) -> dict:
    amount = _amount(amount, "Budget")
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('total_budget', ?)", (str(float(amount)),))
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('budget_mode', 'manual')")
    return {**budget_summary(conn), "budget_mode": "manual"}


def _adjust_auto_budget(conn, delta: float) -> None:
    """In auto mode the overall budget is the sum of the trip budgets."""
    if budget_mode(conn) == "auto" and delta:
        new = max(0.0, total_budget(conn) + delta)
        if not math.isfinite(new) or new > 1000 * MAX_AMOUNT:
            raise IfGoError("The overall budget would be too large. Nothing was changed.")
        conn.execute("INSERT OR REPLACE INTO settings VALUES ('total_budget', ?)", (str(_money(new)),))


def net_spent(conn) -> float:
    return _money(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ledger").fetchone()[0])


def budget_summary(conn) -> dict:
    total, spent = total_budget(conn), net_spent(conn)
    return {"total_budget": total, "net_spent": spent, "remaining": _money(total - spent)}


def get_trip(conn, trip_id: str) -> dict:
    t = row(conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)))
    if not t and isinstance(trip_id, str):  # forgive case and spaces from speech: "t-goa-1"
        t = row(conn.execute("SELECT * FROM trips WHERE upper(id)=upper(?)", (trip_id.strip(),)))
    if not t:
        known = [r[0] for r in conn.execute("SELECT id FROM trips ORDER BY created_at DESC LIMIT 5")]
        hint = f" Known trips: {', '.join(known)}." if known else " There are no trips yet; create one with create_trip."
        raise IfGoError(f"No trip with id {trip_id!r}.{hint}")
    return t


def trip_preferences(trip: dict) -> dict:
    try:
        return json.loads(trip.get("preferences") or "{}")
    except (TypeError, ValueError):
        return {}


def get_event(conn, key: str | None) -> dict | None:
    if not key:
        return None
    return row(conn.execute("SELECT * FROM events WHERE key=?", (key,)))


def overlaps(a: dict, b: dict, conn=None) -> bool:
    """Do two trips need the traveller at the same time? With ``conn``, confirmed travel that leaves
    before the start date or lands after the end date (overnight, long-haul) extends the window."""
    if conn is None:
        return _d(a["start_date"]) <= _d(b["end_date"]) and _d(b["start_date"]) <= _d(a["end_date"])
    (a0, a1), (b0, b1) = _occupied(conn, a), _occupied(conn, b)
    return a0 <= b1 and b0 <= a1


def _occupied(conn, trip: dict) -> tuple[int, int]:
    """(first, last) minute the trip occupies: its whole dates, widened by confirmed travel."""
    lo = _d(trip["start_date"]).toordinal() * 1440
    hi = _d(trip["end_date"]).toordinal() * 1440 + 1439
    for i in _confirmed_items(conn, trip["id"]):
        if _kind_group(i) != "transport":
            continue
        d = _details(i)
        dep, arr = _safe_min(d.get("departure_time")), _safe_min(d.get("arrival_time"))
        lo = min(lo, _d(i["depart_date"]).toordinal() * 1440 + (dep if dep is not None else 0))
        hi = max(hi, _d(i["arrive_date"]).toordinal() * 1440 + (arr if arr is not None else 1439))
    return lo, hi


# --------------------------------------------------------------------------
# 1. Conditional commitment engine
# --------------------------------------------------------------------------

def create_event(conn, key: str, description: str, likelihood: float = 0.5) -> dict:
    key = "_".join(str(key or "").strip().lower().split())
    if not key:
        raise IfGoError("Give an event_key, a short snake_case name such as 'visa_approval'.")
    if likelihood is None or not 0 <= likelihood <= 1:
        raise IfGoError("likelihood must be between 0 and 1.")
    description = str(description or "").strip() or key.replace("_", " ")
    conn.execute(
        "INSERT INTO events (key, description, likelihood) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET description=excluded.description, likelihood=excluded.likelihood",
        (key, description, likelihood))
    return get_event(conn, key)


def create_trip(conn, title: str, origin: str, destination: str, start_date: str, end_date: str,
                budget_cap: float, priority: int, condition_event: str | None = None,
                condition_description: str | None = None, likelihood: float = 0.5,
                needs_hotel: bool = True, notes: str = "") -> dict:
    start_date, end_date = _iso(start_date), _iso(end_date)
    condition_event = str(condition_event).strip() if condition_event is not None and str(condition_event).strip() else None
    if _d(end_date) < _d(start_date):
        raise IfGoError("end_date is before start_date.")
    if (_d(end_date) - _d(start_date)).days > 60:
        raise IfGoError("Trips can be at most 60 days long.")
    if not origin or not str(origin).strip() or not destination or not str(destination).strip():
        raise IfGoError("Give both an origin and a destination city.")
    origin, destination = market.canonical(origin), market.canonical(destination)
    if origin.lower() == destination.lower():
        raise IfGoError("Origin and destination are the same city.")
    budget_cap = _amount(budget_cap, "budget_cap")
    try:
        priority = int(priority)
    except (TypeError, ValueError, OverflowError):
        raise IfGoError("priority must be 1 (low) .. 5 (critical).") from None
    if not 1 <= priority <= 5:
        raise IfGoError("priority must be 1 (low) .. 5 (critical).")
    title = (title or "").strip() or f"Trip to {destination}"
    if likelihood is None or not 0 <= likelihood <= 1:
        raise IfGoError("likelihood must be between 0 and 1.")
    condition_event = "_".join(str(condition_event).strip().lower().split()) if condition_event else None
    with _tx(conn):  # all or nothing: event, trip, budget and market inventory
        if condition_event and not get_event(conn, condition_event):
            create_event(conn, condition_event, condition_description or condition_event, likelihood)
        n = conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0] + 1
        prefix = "".join(ch for ch in destination.upper() if ch.isalnum())[:3] or "TRP"
        while conn.execute("SELECT 1 FROM trips WHERE id=?", (f"T-{prefix}-{n}",)).fetchone():
            n += 1
        trip_id = f"T-{prefix}-{n}"
        ev = get_event(conn, condition_event)
        status = ("eligible" if not ev or ev["status"] == "confirmed"
                  else "dropped" if ev["status"] == "rejected" else "waiting")
        conn.execute(
            "INSERT INTO trips (id,title,origin,destination,start_date,end_date,budget_cap,priority,"
            "condition_event,needs_hotel,status,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (trip_id, title, origin, destination, start_date, end_date, budget_cap,
             priority, condition_event, int(needs_hotel), status, notes or ""))
        _adjust_auto_budget(conn, budget_cap)
        trip = get_trip(conn, trip_id)
        market.ensure_trip(conn, trip)
    return trip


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
    # 'dropped' is only ever set by a rejected condition, so a corrected event brings the trip back
    for t in rows(conn.execute("SELECT * FROM trips WHERE status IN ('waiting','eligible') "
                               "OR (status='dropped' AND condition_event IS NOT NULL)")):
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
    destination = market.canonical(destination) if destination and str(destination).strip() else None
    origin = market.canonical(origin) if origin and str(origin).strip() else None
    on_date = _iso(on_date) if on_date and str(on_date).strip() else None
    if kind and kind not in ("flight", "train", "hotel", "activity"):
        raise IfGoError("kind must be flight, train, hotel or activity.")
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


def _apply_hard_filters(items: list[dict], kind_group: str, prefs: dict) -> list[dict]:
    """Preferences that remove options (only when set)."""
    if prefs.get("refundable_only"):
        items = [i for i in items if i["refundable"]]
    if kind_group == "transport" and prefs.get("transport") in ("flight", "train"):
        items = [i for i in items if i["kind"] == prefs["transport"]]
    if kind_group == "stay" and prefs.get("min_hotel_rating"):
        items = [i for i in items if (_details(i).get("rating") or 0) >= prefs["min_hotel_rating"]]
    return items


def _candidates(conn, trip: dict, refundable_only: bool) -> dict[str, list[dict]]:
    prefs = trip_preferences(trip)
    raw = _raw_candidates(conn, trip, refundable_only or bool(prefs.get("refundable_only")))
    return {"outbound": _apply_hard_filters(raw["outbound"], "transport", prefs),
            "return": _apply_hard_filters(raw["return"], "transport", prefs),
            "hotel": _apply_hard_filters(raw["hotel"], "stay", prefs)}


def _stay_end(trip: dict) -> str:
    """Check-out a stay must reach: the end date, or the next morning for a same-day trip."""
    start, end = _d(trip["start_date"]), _d(trip["end_date"])
    return str(max(end, start + timedelta(days=1)))


def _raw_candidates(conn, trip: dict, refundable_only: bool) -> dict[str, list[dict]]:
    start, end = _d(trip["start_date"]), _d(trip["end_date"])
    ref = " AND refundable=1" if refundable_only else ""
    out = rows(conn.execute(
        "SELECT * FROM inventory WHERE kind IN ('flight','train') AND seats>0 AND lower(origin)=lower(?) "
        "AND lower(destination)=lower(?) AND depart_date BETWEEN ? AND ? AND arrive_date BETWEEN ? AND ?" + ref
        + " ORDER BY price",
        (trip["origin"], trip["destination"], str(start - timedelta(days=1)), str(start), str(start), str(end))))
    ret = rows(conn.execute(
        "SELECT * FROM inventory WHERE kind IN ('flight','train') AND seats>0 AND lower(origin)=lower(?) "
        "AND lower(destination)=lower(?) AND depart_date=?" + ref + " ORDER BY price",
        (trip["destination"], trip["origin"], str(end))))
    hotel = []
    if trip["needs_hotel"]:
        hotel = rows(conn.execute(
            "SELECT * FROM inventory WHERE kind='hotel' AND seats>0 AND lower(destination)=lower(?) "
            "AND depart_date<=? AND arrive_date>=?" + ref + " ORDER BY price",
            (trip["destination"], str(start), _stay_end(trip))))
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


def _ensure_prior_day(conn, trip: dict) -> None:
    """Generate the previous day's outbound departures whenever no travellable outbound/return pair
    exists for this trip as booked, under its preferences or with refundable-only on top."""
    prior = str(_d(trip["start_date"]) - timedelta(days=1))
    if conn.execute("SELECT 1 FROM inventory WHERE kind IN ('flight','train') AND lower(origin)=lower(?) "
                    "AND lower(destination)=lower(?) AND depart_date=? LIMIT 1",
                    (trip["origin"], trip["destination"], prior)).fetchone():
        return
    confirmed = _confirmed_items(conn, trip["id"])
    cur_out = next((i for i in confirmed if _bslot(trip, i) == "outbound"), None)
    ign = cur_out["booking_id"] if cur_out else None
    booked_ret = next((l for s, l, _ in _travel_legs(conn, trip) if s == "return"), None)
    prefs = trip_preferences(trip)
    for extra in ({}, {"refundable_only": True}):
        tp = {**trip, "preferences": json.dumps({**prefs, **extra})}
        outs = [i for i in _leg_candidates(conn, tp, "outbound", ign)[0] if not cur_out or i["id"] != cur_out["id"]]
        rets = [booked_ret] if booked_ret else _leg_candidates(conn, tp, "return", ign)[0]
        if not any(_leg_conflict(o, r) is None for o in outs for r in rets):
            market.ensure_transport(conn, trip["origin"], trip["destination"], prior)
            return


def build_packages(conn, trip: dict) -> dict[str, Package | None]:
    """Cheapest package and fully-refundable ('flexible') package for a trip."""
    result: dict[str, Package | None] = {}
    market.ensure_trip(conn, trip)  # same preference-aware inventory (incl. prior-day) as compare_options
    _ensure_prior_day(conn, trip)
    for label, ref_only in (("cheapest", False), ("flexible", True)):
        c = _candidates(conn, trip, ref_only)
        legs = ["outbound", "return"] + (["hotel"] if trip["needs_hotel"] else [])
        if any(not c[leg] for leg in legs):
            result[label] = None
            continue
        pairs = [(o["price"] + r["price"], k, o, r) for k, (o, r) in
                 enumerate((o, r) for o in c["outbound"] for r in c["return"]) if not _leg_conflict(o, r)]
        if not pairs:
            result[label] = None
            continue
        _, _, o, r = min(pairs, key=lambda x: (x[0], x[1]))
        result[label] = Package(label, [o, r] + ([c["hotel"][0]] if trip["needs_hotel"] else []))
    return result


# --------------------------------------------------------------------------
# 2. Multi-scenario decision engine
# --------------------------------------------------------------------------

def _active_trips(conn) -> list[dict]:
    return rows(conn.execute(
        "SELECT * FROM trips WHERE status IN ('waiting','eligible','booked') ORDER BY priority DESC, start_date"))


def detect_conflicts(conn) -> list[dict]:
    trips = [t for t in _active_trips(conn) if not _condition_rejected(conn, t)]  # rejected: not going ahead
    out = []
    for i, a in enumerate(trips):
        for b in trips[i + 1:]:
            if overlaps(a, b, conn):
                hi, lo = (a, b) if a["priority"] >= b["priority"] else (b, a)
                out.append({"higher_priority": hi["id"], "lower_priority": lo["id"],
                            "dates": f"{hi['start_date']}..{hi['end_date']} vs {lo['start_date']}..{lo['end_date']}"})
    return out


def _booked_cost(conn, trip_id: str) -> float:
    return _money(conn.execute(
        "SELECT COALESCE(SUM(price_paid),0) FROM bookings WHERE trip_id=? AND status='confirmed'",
        (trip_id,)).fetchone()[0])


def _cancel_split(price_paid: float, fee_pct: float) -> tuple[float, float]:
    """(refund, fee) for cancelling one booking, rounded exactly as execution records them."""
    fee = _money(price_paid * fee_pct / 100)
    return _money(price_paid - fee), fee


def _cancel_refund_estimate(conn, trip_id: str) -> tuple[float, float]:
    fee = refund = 0.0
    for b in rows(conn.execute(
            "SELECT b.price_paid, i.cancel_fee_pct FROM bookings b JOIN inventory i ON i.id=b.inventory_id "
            "WHERE b.trip_id=? AND b.status='confirmed'", (trip_id,))):
        r, f = _cancel_split(b["price_paid"], b["cancel_fee_pct"])
        fee += f
        refund += r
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
    rivals = [u for u in trips if u["id"] != trip["id"] and not _condition_rejected(conn, u)
              and overlaps(trip, u, conn)]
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
        bad = misfits(conn, trip)
        if bad:
            reasons.append(f"Booked for {_booked_cost(conn, trip['id']):.0f}, but {len(bad)} booking(s) no longer fit "
                           "the trip: " + " ".join(m["reason"] for m in bad) + " Use change_booking or cancel_booking.")
        else:
            reasons.append(f"Booked for {_booked_cost(conn, trip['id']):.0f}; nothing requires a change.")
        missing = missing_slots(conn, trip)
        if missing:
            reasons.append(_missing_sentence(missing))
        return verdict("KEEP", missing=missing, misfits=bad)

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
    if not i and isinstance(inv_id, str):
        i = row(conn.execute("SELECT * FROM inventory WHERE upper(id)=upper(?)", (inv_id.strip(),)))
    if not i:
        raise IfGoError(f"No item with id {inv_id!r}. Use search_flights, search_stays or search_activities "
                        "to get valid ids.")
    return i


def _trip_fp(t: dict) -> str:
    """What a quote depends on. If any of it changes, pending quotes for the trip go stale."""
    return json.dumps([t[k] for k in ("origin", "destination", "start_date", "end_date", "needs_hotel")])


def _condition_rejected(conn, t: dict) -> dict | None:
    ev = get_event(conn, t["condition_event"])
    return ev if ev and ev["status"] == "rejected" else None


def _refuse_if_rejected(conn, t: dict) -> None:
    ev = _condition_rejected(conn, t)
    if ev:
        raise IfGoError(f"Trip {t['id']} depends on '{ev['description']}', which was rejected, so it will not "
                        "happen. Nothing was charged. Cancel its bookings with cancel_booking instead.")


def _refuse_if_stale(t: dict, p: dict) -> None:
    if p.get("trip_fp") != _trip_fp(t):  # missing = quoted by an older version: also stale
        raise IfGoError(f"Trip {t['id']} changed (dates, cities or hotel need) after this was quoted, so the "
                        "quote is out of date. Nothing was charged; request it again.")


def _condition_pending(conn, t: dict) -> dict | None:
    ev = get_event(conn, t["condition_event"])
    return ev if ev and ev["status"] == "pending" else None


def _overruns(conn, t: dict, amount: float) -> dict:
    return {"trip": _money(max(0.0, amount - (t["budget_cap"] - _trip_net(conn, t["id"])))),
            "overall": _money(max(0.0, amount - budget_summary(conn)["remaining"]))}


def _risks(conn, t: dict, amount: float) -> list[str]:
    """Warnings a quote for ``amount`` on trip ``t`` carries right now."""
    out = []
    over = _overruns(conn, t, amount)
    if over["trip"] > 0.005:
        out.append("over the trip budget")
    if over["overall"] > 0.005:
        out.append("over the overall budget")
    if _condition_pending(conn, t):
        out.append("the trip's condition is still pending")
    return out


def _refuse_new_risks(conn, t: dict, amount: float, p: dict) -> None:
    """Approval never charges under a warning the traveller did not hear when it was quoted."""
    if "risks" not in p or "overruns" not in p:  # quoted by an older version: stale
        raise IfGoError("This quote was made by an older version and does not record its warnings. Nothing was "
                        "charged; request a fresh quote.")
    new = [r for r in _risks(conn, t, amount) if r not in p["risks"]]
    quoted, now = p.get("overruns") or {}, _overruns(conn, t, amount)
    for k, label in (("trip", "trip"), ("overall", "overall")):
        if now[k] > float(quoted.get(k, 0)) + 0.005:
            new.append(f"{_inr(now[k])} over the {label} budget (quoted {_inr(float(quoted.get(k, 0)))})")
    if new:
        raise IfGoError(f"Since this was quoted, the charge became {_join(new)}. Nothing was charged; "
                        "request a fresh quote so the traveller hears the new warning.")


def _norm_token(token) -> str:
    return str(token or "").strip().upper()


def _confirmed_booking(conn, booking_id: str) -> dict:
    bid = str(booking_id or "").strip().upper()
    b = row(conn.execute("SELECT * FROM bookings WHERE upper(id)=?", (bid,)))
    if not b:
        raise IfGoError(f"No booking with id {booking_id!r}.")
    if b["status"] != "confirmed":
        raise IfGoError(f"Booking {b['id']} is {b['status']}, not confirmed, so it cannot be changed or cancelled.")
    return b


def request_booking(conn, trip_id: str, inventory_ids: list[str] | None = None,
                    package: str = "recommended") -> dict:
    t = get_trip(conn, trip_id)
    trip_id = t["id"]
    if isinstance(inventory_ids, str):
        inventory_ids = [x.strip() for x in inventory_ids.split(",") if x.strip()]
    if t["status"] == "dropped":
        raise IfGoError(f"Trip {trip_id} was dropped because its condition was rejected, so it cannot be booked. "
                        "If that was a mistake, correct it with set_event_status and the trip comes back; "
                        "otherwise create a new trip.")
    if t["status"] == "cancelled":
        raise IfGoError(f"Trip {trip_id} is cancelled; it cannot be booked. Create a new trip instead.")
    _refuse_if_rejected(conn, t)
    if t["status"] == "booked" and not inventory_ids:
        raise IfGoError(f"Trip {trip_id} is already booked as a package. To add or swap items, use book_item "
                        "with specific item ids, or change_booking.")
    if inventory_ids:
        if len(set(inventory_ids)) != len(inventory_ids):
            raise IfGoError("The same item is listed twice; each item can be booked once per trip.")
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
    _check_slots(conn, t, items)
    total = sum(i["price"] for i in items)
    remaining = budget_summary(conn)["remaining"]
    warn = "" if total <= remaining else f" WARNING: exceeds remaining overall budget {remaining:.0f}."
    trip_left = t["budget_cap"] - _trip_net(conn, trip_id)
    if total > trip_left + 0.005:
        warn += f" WARNING: over trip budget by {_inr(total - trip_left)}."
    if _condition_pending(conn, t):
        warn += " NOTE: the trip's condition is still pending."
    for i in items:
        if not _item_fits_route(t, i):
            warn += f" NOTE: {i['id']} is not on this trip's route or dates."
    clashes = _itinerary_clashes(conn, t, items)
    _refuse_impossible(clashes)
    for why in clashes.values():
        warn += f" NOTE: {why}."
    lines = "; ".join(f"{i['id']} {i['provider']} {i['kind']} {i['depart_date']} = {i['price']:.0f}"
                      f"{'' if i['refundable'] else ' (non-refundable)'}" for i in items)
    return _new_auth(conn, "book", {"trip_id": trip_id, "inventory_ids": [i["id"] for i in items],
                                    "trip_fp": _trip_fp(t), "clashes": sorted(clashes),
                                    "risks": _risks(conn, t, total), "overruns": _overruns(conn, t, total)},
                     f"Book {t['title']}: {lines}. Total {total:.0f}.{warn}", total)


def request_cancellation(conn, trip_id: str | None = None, booking_id: str | None = None) -> dict:
    if booking_id:
        b = _confirmed_booking(conn, booking_id)
        booking_id = b["id"]
        if trip_id and str(trip_id).strip() and get_trip(conn, trip_id)["id"] != b["trip_id"]:
            raise IfGoError(f"Booking {booking_id} belongs to trip {b['trip_id']}, not {trip_id}. "
                            "Give just the booking_id, or just the trip_id to cancel the whole trip.")
        bookings, trip_id = [b], b["trip_id"]
    elif trip_id:
        trip_id = get_trip(conn, trip_id)["id"]
        bookings = rows(conn.execute("SELECT * FROM bookings WHERE trip_id=? AND status='confirmed'", (trip_id,)))
        if not bookings:
            raise IfGoError(f"Trip {trip_id} has no confirmed bookings to cancel.")
    else:
        raise IfGoError("Give a trip_id or booking_id.")
    refund = fee = 0.0
    for b in bookings:
        r, f = _cancel_split(b["price_paid"], _inv(conn, b["inventory_id"])["cancel_fee_pct"])
        fee += f
        refund += r
    refund, fee = _money(refund), _money(fee)
    t = get_trip(conn, trip_id)
    what = f"booking {booking_id}" if booking_id else f"all {len(bookings)} booking(s) of {t['title']}"
    return _new_auth(conn, "cancel", {"trip_id": trip_id, "booking_ids": [b["id"] for b in bookings],
                                      "whole_trip": booking_id is None},
                     f"Cancel {what}. Refund {_inr(refund)}, cancellation fees {_inr(fee)} "
                     f"(the ledger reverses the full {_inr(refund + fee)} and charges the {_inr(fee)} fee).", -refund)


def request_modification(conn, booking_id: str, new_inventory_id: str) -> dict:
    b = _confirmed_booking(conn, booking_id)
    booking_id = b["id"]
    old, new = _inv(conn, b["inventory_id"]), _inv(conn, new_inventory_id)
    new_inventory_id = new["id"]
    if old["id"] == new["id"]:
        raise IfGoError("That is the item already booked.")
    if _kind_group(old) != _kind_group(new):
        raise IfGoError(f"Can only swap like for like: {old['id']} is a {_kind_group(old)}, "
                        f"{new['id']} is a {_kind_group(new)}.")
    if new["seats"] <= 0:
        raise IfGoError(f"{new['id']} is sold out.")
    t = get_trip(conn, b["trip_id"])
    if t["status"] in ("cancelled", "dropped"):
        raise IfGoError(f"Trip {t['id']} is {t['status']}; its bookings can only be cancelled.")
    _refuse_if_rejected(conn, t)
    new_slot = _modified_slot(t, b, old, new)
    _check_leg(t, new_slot, booking_id, new)
    _check_slots(conn, t, [new], ignore_booking=booking_id, slot_override=new_slot)
    refund_old, fee = _cancel_split(b["price_paid"], old["cancel_fee_pct"])
    delta = _money(new["price"] - refund_old)
    warn = ""
    trip_left = t["budget_cap"] - _trip_net(conn, t["id"])
    if delta > trip_left + 0.005:
        warn += f" WARNING: over trip budget by {_inr(delta - trip_left)}."
    if delta > budget_summary(conn)["remaining"] + 0.005:
        warn += " WARNING: exceeds remaining overall budget."
    if _condition_pending(conn, t):
        warn += " NOTE: the trip's condition is still pending."
    if _fits(t, new_slot.split(":")[0], new) is not None:
        warn += f" NOTE: {new['id']} is not on this trip's route or dates."
    clashes = _itinerary_clashes(conn, t, [new], ignore_booking=booking_id, new_slots={new["id"]: new_slot})
    _refuse_impossible(clashes)
    for why in clashes.values():
        warn += f" NOTE: {why}."
    return _new_auth(conn, "modify", {"booking_id": booking_id, "new_inventory_id": new_inventory_id,
                                      "trip_id": b["trip_id"], "trip_fp": _trip_fp(t),
                                      "clashes": sorted(clashes), "risks": _risks(conn, t, delta),
                                      "overruns": _overruns(conn, t, delta)},
                     f"Replace {old['id']} ({_inr(b['price_paid'])}) with {new['id']} {new['provider']} "
                     f"{new['depart_date']} ({_inr(new['price'])}). Fee on old booking {_inr(fee)}; "
                     f"net {'charge' if delta >= 0 else 'refund'} {_inr(abs(delta))}."
                     + ("" if new["refundable"] and new["cancel_fee_pct"] < 100 else
                        f" Non-refundable: changing or cancelling {new['id']} later forfeits the full "
                        f"{_inr(new['price'])}.") + warn, delta)


def reject_action(conn, token: str) -> dict:
    token = _norm_token(token)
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
    t = get_trip(conn, p["trip_id"])
    if t["status"] in ("cancelled", "dropped"):
        raise IfGoError(f"Trip {t['id']} is {t['status']}; nothing was charged.")
    _refuse_if_rejected(conn, t)
    _refuse_if_stale(t, p)
    items = [_inv(conn, i) for i in p["inventory_ids"]]
    _check_slots(conn, t, items)
    _refuse_new_clashes(conn, t, items, p)
    _refuse_new_risks(conn, t, sum(i["price"] for i in items), p)
    ids = []
    for inv_id in p["inventory_ids"]:
        i = _inv(conn, inv_id)
        if i["seats"] <= 0:
            raise IfGoError(f"{inv_id} sold out before approval; nothing was charged.")
        bid = _new_booking_id(conn)
        conn.execute("UPDATE inventory SET seats=seats-1 WHERE id=?", (inv_id,))
        conn.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status, slot) "
                     "VALUES (?,?,?,?, 'confirmed', ?)", (bid, p["trip_id"], inv_id, i["price"], _slot(t, i)))
        conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'charge', ?, ?)",
                     (p["trip_id"], bid, i["price"], f"{i['provider']} {i['kind']} {inv_id}"))
        ids.append(bid)
    conn.execute("UPDATE trips SET status='booked' WHERE id=?", (p["trip_id"],))
    return ids


def _cancel_one(conn, b: dict, new_status: str = "cancelled") -> None:
    i = _inv(conn, b["inventory_id"])
    refund, fee = _cancel_split(b["price_paid"], i["cancel_fee_pct"])
    conn.execute("UPDATE bookings SET status=?, refund=?, fee=?, updated_at=datetime('now') WHERE id=?",
                 (new_status, refund, fee, b["id"]))
    conn.execute("UPDATE inventory SET seats=seats+1 WHERE id=?", (i["id"],))
    conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'refund', ?, ?)",
                 (b["trip_id"], b["id"], -b["price_paid"], f"reverse {i['id']}"))
    if fee:
        conn.execute("INSERT INTO ledger (trip_id, booking_id, entry_type, amount, note) VALUES (?,?, 'fee', ?, ?)",
                     (b["trip_id"], b["id"], fee, f"cancellation fee {i['cancel_fee_pct']:.0f}% on {i['id']}"))


def _execute_cancel(conn, p: dict) -> list[str]:
    if p["whole_trip"]:
        now = {r[0] for r in conn.execute("SELECT id FROM bookings WHERE trip_id=? AND status='confirmed'",
                                          (p["trip_id"],))}
        if now != set(p["booking_ids"]):
            raise IfGoError(f"Trip {p['trip_id']}'s bookings changed after this cancellation was quoted. "
                            "Nothing was refunded or cancelled; request the cancellation again.")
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
    t = get_trip(conn, b["trip_id"])
    if t["status"] in ("cancelled", "dropped"):
        raise IfGoError(f"Trip {t['id']} is {t['status']}; nothing was charged.")
    _refuse_if_rejected(conn, t)
    _refuse_if_stale(t, p)
    new_slot = _modified_slot(t, b, _inv(conn, b["inventory_id"]), new)
    _check_leg(t, new_slot, b["id"], new)
    _check_slots(conn, t, [new], ignore_booking=b["id"], slot_override=new_slot)
    _refuse_new_clashes(conn, t, [new], p, ignore_booking=b["id"], new_slots={new["id"]: new_slot})
    _refuse_new_risks(conn, t, _money(new["price"] - _cancel_split(b["price_paid"],
                                                                    _inv(conn, b["inventory_id"])["cancel_fee_pct"])[0]), p)
    _cancel_one(conn, b, "replaced")
    nid = _new_booking_id(conn)
    conn.execute("UPDATE inventory SET seats=seats-1 WHERE id=?", (new["id"],))
    conn.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status, slot) "
                 "VALUES (?,?,?,?, 'confirmed', ?)", (nid, b["trip_id"], new["id"], new["price"], new_slot))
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


class _VerificationFailed(Exception):
    def __init__(self, check: dict):
        self.check = check


def approve_action(conn, token: str) -> dict:
    """Execute, read back and verify in ONE transaction: SUCCESS means committed and checked;
    a failed check rolls everything back, so nothing is charged."""
    token = _norm_token(token)
    a = None
    try:
        with _tx(conn):
            a = row(conn.execute("SELECT * FROM authorizations WHERE token=?", (token,)))
            if not a or a["status"] != "pending":
                raise IfGoError(f"No pending authorization {token!r}. Request the action again.")
            p = json.loads(a["payload"])
            run = {"book": _execute_book, "cancel": _execute_cancel, "modify": _execute_modify}[a["action"]]
            touched = run(conn, p)
            check = _verify(conn, a["action"], p, touched)
            if not check["verified"]:
                raise _VerificationFailed(check)
            conn.execute("UPDATE authorizations SET status='approved' WHERE token=?", (token,))
            result = {"token": token, "action": a["action"], "summary": a["summary"], "result": "SUCCESS",
                      **check, "budget": budget_summary(conn)}
    except IfGoError:
        conn.execute("UPDATE authorizations SET status='rejected' WHERE token=? AND status='pending'", (token,))
        raise
    except _VerificationFailed as e:
        conn.execute("UPDATE authorizations SET status='rejected' WHERE token=? AND status='pending'", (token,))
        return {"token": token, "action": a["action"], "summary": a["summary"], "result": "FAILED_VERIFICATION",
                **e.check, "note": "Rolled back: nothing was charged or changed.", "budget": budget_summary(conn)}
    return result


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
    if trip_id and str(trip_id).strip():
        trip_id = get_trip(conn, trip_id)["id"]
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

# --------------------------------------------------------------------------
# 5. Slots: what a trip can hold (Change 4)
# --------------------------------------------------------------------------
# outbound: 1 transport leaving the trip's origin; return: 1 transport leaving
# the destination; stay: 1 hotel; activities: each activity id once.

SLOT_LABEL = {"outbound": "outbound travel", "return": "return travel", "stay": "stay"}


def _kind_group(item: dict) -> str:
    return {"hotel": "stay", "activity": "activity"}.get(item["kind"], "transport")


def _slot(trip: dict, item: dict) -> str:
    group = _kind_group(item)
    if group == "activity":
        return f"activity:{item['id']}"
    if group == "stay":
        return "stay"
    return "return" if (item["origin"] or "").lower() == trip["destination"].lower() else "outbound"


def _bslot(trip: dict, i: dict) -> str:
    """Slot of a confirmed booking row from _confirmed_items: the one recorded at booking time
    (so a later change of cities never relabels the old return as outbound)."""
    return i.get("booking_slot") or _slot(trip, i)


def _modified_slot(trip: dict, b: dict, old: dict, new: dict) -> str:
    """A like-for-like swap keeps the travel leg of the booking it replaces."""
    if _kind_group(new) == "transport":
        return b.get("slot") or _slot(trip, old)
    return _slot(trip, new)


def _slot_label(slot: str) -> str:
    return SLOT_LABEL.get(slot) or f"activity {slot.split(':', 1)[1]}"


def _confirmed_items(conn, trip_id: str) -> list[dict]:
    return rows(conn.execute(
        "SELECT b.id AS booking_id, b.price_paid, b.slot AS booking_slot, i.* FROM bookings b "
        "JOIN inventory i ON i.id=b.inventory_id "
        "WHERE b.trip_id=? AND b.status='confirmed' ORDER BY b.id", (trip_id,)))


def _taken_slots(conn, trip: dict, ignore_booking: str | None = None) -> dict[str, str]:
    return {_bslot(trip, i): i["booking_id"] for i in _confirmed_items(conn, trip["id"])
            if i["booking_id"] != ignore_booking}


def _check_slots(conn, trip: dict, items: list[dict], ignore_booking: str | None = None,
                 slot_override: str | None = None) -> None:
    """Refuse items whose slot is already filled. Raises before anything is charged."""
    taken = _taken_slots(conn, trip, ignore_booking)
    seen: dict[str, str] = {}
    for i in items:
        s = slot_override or _slot(trip, i)
        if s in taken:
            what = f"activity {i['id']}" if s.startswith("activity:") else f"its {_slot_label(s)}"
            raise IfGoError(f"Trip {trip['id']} already booked {what} ({taken[s]}). Nothing was charged. "
                            "Use change_booking to swap it.")
        if s in seen:
            raise IfGoError(f"{seen[s]} and {i['id']} both fill the {_slot_label(s)} of trip {trip['id']}; "
                            "a trip holds one of each. Nothing was charged.")
        seen[s] = i["id"]


def misfits(conn, trip: dict) -> list[dict]:
    """Confirmed bookings that no longer fit the trip (after a change of dates, cities or hotel need)."""
    out = []
    for i in _confirmed_items(conn, trip["id"]):
        slot = _bslot(trip, i)
        why = _fits(trip, slot.split(":")[0], i)
        if why:
            out.append({"booking_id": i["booking_id"], "item_id": i["id"], "slot": slot.split(":")[0],
                        "reason": f"{i['id']} {why}."})
    legs = {s: i for s, i, _ in _travel_legs(conn, trip)}
    if "outbound" in legs and "return" in legs:
        why = _leg_conflict(legs["outbound"], legs["return"])
        if why and not any(m["booking_id"] == legs["return"]["booking_id"] for m in out):
            out.append({"booking_id": legs["return"]["booking_id"], "item_id": legs["return"]["id"],
                        "slot": "return", "reason": f"Impossible itinerary: {why}."})
    flagged = {m["booking_id"] for m in out}
    acts_ok = [i for i in _confirmed_items(conn, trip["id"]) if i["kind"] == "activity"
               and i["booking_id"] not in flagged and _fits(trip, "activity", i) is None]
    for k, a in enumerate(acts_ok):
        for b in acts_ok[k + 1:]:
            why = _act_overlap(a, b)
            if why and b["booking_id"] not in flagged:
                later = max(a, b, key=lambda x: x["booking_id"])
                out.append({"booking_id": later["booking_id"], "item_id": later["id"], "slot": "activity",
                            "reason": f"Timing clash: {why}."})
                flagged.add(later["booking_id"])
    for i in _confirmed_items(conn, trip["id"]):
        if i["kind"] == "activity" and i["booking_id"] not in flagged:
            why = _activity_clash(conn, trip, i)
            if why:
                out.append({"booking_id": i["booking_id"], "item_id": i["id"], "slot": "activity",
                            "reason": f"Timing clash: {why}."})
    return out


def missing_slots(conn, trip: dict) -> list[str]:
    """Slots with no booking that fits the trip as it is now."""
    bad = {m["booking_id"] for m in misfits(conn, trip)}
    taken = {s for s, b in _taken_slots(conn, trip).items() if b not in bad}
    want = ["outbound", "return"] + (["stay"] if trip["needs_hotel"] else [])
    return [s for s in want if s not in taken]


def _missing_sentence(missing: list[str]) -> str:
    names = [{"outbound": "Outbound travel", "return": "Return", "stay": "Stay"}[m] for m in missing]
    if len(names) > 1:
        names = [names[0]] + [n.lower() for n in names[1:]]
    return f"{_join(names)} not booked yet."


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _trip_net(conn, trip_id: str) -> float:
    return _money(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE trip_id=?",
                               (trip_id,)).fetchone()[0])


def _fits(trip: dict, slot: str, item: dict) -> str | None:
    """None if the item fits the trip in that slot, else a plain reason."""
    o, d = trip["origin"].lower(), trip["destination"].lower()
    start, end = trip["start_date"], trip["end_date"]
    io, idst, dep, arr = (item["origin"] or "").lower(), item["destination"].lower(), item["depart_date"], item["arrive_date"]
    if slot == "outbound":
        if (io, idst) != (o, d):
            return f"goes {item['origin']} → {item['destination']}, but the trip is now {trip['origin']} → {trip['destination']}"
        if not (str(_d(start) - timedelta(days=1)) <= dep <= start and start <= arr <= end):
            return (f"departs {dep}" + (f" and arrives {arr}" if arr != dep else "")
                    + f", but the trip now starts {start}")
    elif slot == "return":
        if (io, idst) != (d, o):
            return f"goes {item['origin']} → {item['destination']}, but the trip now returns {trip['destination']} → {trip['origin']}"
        if dep != end:
            return f"departs {dep}, but the trip now ends {end}"
    elif slot == "stay":
        if not trip["needs_hotel"]:
            return "the trip no longer needs a hotel"
        if idst != d:
            return f"is in {item['destination']}, but the trip now goes to {trip['destination']}"
        if not (dep <= start and arr >= _stay_end(trip)):
            return f"covers {dep} to {arr}, but the trip now needs {start} to {_stay_end(trip)}"
    else:
        if idst != d:
            return f"is in {item['destination']}, but the trip now goes to {trip['destination']}"
        if not start <= dep <= end:
            return f"is on {dep}, outside the new dates {start} to {end}"
    return None


ARRIVAL_BUFFER_MIN, DEPARTURE_BUFFER_MIN = 60, 120  # settle in after arriving; get to the station/airport


def _hhmm_min(hhmm: str) -> int:
    if not isinstance(hhmm, str) or not re.fullmatch(r"\d{1,2}:\d{2}", hhmm.strip()):
        raise ValueError(f"bad time {hhmm!r}")
    h, m = (int(x) for x in hhmm.strip().split(":"))
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"bad time {hhmm!r}")  # callers treat unusable times as absent
    return h * 60 + m


def _at(day: str, hhmm: str) -> int:
    """Minutes since day zero, so times on different dates compare correctly."""
    return _d(day).toordinal() * 1440 + _hhmm_min(hhmm)


TURNAROUND_MIN = 120  # the return cannot leave sooner than this after the outbound lands


def _leg_conflict(out: dict, ret: dict) -> str | None:
    """Why this return cannot follow this outbound (None if it can, or if times are unknown)."""
    od, rd = _details(out), _details(ret)
    a, dmin = _safe_min(od.get("arrival_time")), _safe_min(rd.get("departure_time"))
    if a is None or dmin is None:
        return None
    try:
        arrive = _d(out["arrive_date"]).toordinal() * 1440 + a
        depart = _d(ret["depart_date"]).toordinal() * 1440 + dmin
    except IfGoError:
        return None
    if depart < arrive + TURNAROUND_MIN:
        return (f"the return {ret['id']} departs {ret['depart_date']} {rd['departure_time']}, before or too soon after "
                f"the outbound {out['id']} arrives ({out['arrive_date']} {od['arrival_time']})")
    return None


def _clash(act: dict, slot: str, leg: dict) -> str | None:
    """Why activity ``act`` cannot fit around travel ``leg`` in ``slot`` (None if it fits)."""
    d, ld = _details(act), _details(leg)
    try:
        if not d.get("start_time"):
            return None
        start = _at(act["depart_date"], d["start_time"])
        end = start + int(d.get("duration_min") or 0)
        if slot == "outbound" and ld.get("arrival_time"):
            if start < _at(leg["arrive_date"], ld["arrival_time"]) + ARRIVAL_BUFFER_MIN:
                return (f"{act['id']} starts {d['start_time']} on {act['depart_date']}, too soon after the "
                        f"outbound {leg['id']} arrives ({leg['arrive_date']} {ld['arrival_time']})")
        elif slot == "return" and ld.get("departure_time"):
            if end > _at(leg["depart_date"], ld["departure_time"]) - DEPARTURE_BUFFER_MIN:
                return (f"{act['id']} on {act['depart_date']} at {d['start_time']} runs too close to the "
                        f"return {leg['id']}, which departs {leg['depart_date']} {ld['departure_time']}")
    except (ValueError, TypeError, IfGoError):
        return None  # malformed times in hand-written data: never block on them
    return None


def _travel_legs(conn, trip: dict, ignore_booking: str | None = None, extra: list[tuple[str, dict]] = ()) -> list:
    """(slot, item, is_new) for travel that still fits the trip: an obsolete leg about to be
    replaced must not hide or flag activities on the new dates."""
    legs = [(_bslot(trip, i), i, False) for i in _confirmed_items(conn, trip["id"])
            if _kind_group(i) == "transport" and i["booking_id"] != ignore_booking]
    legs += [(slot, i, True) for slot, i in extra]
    return [(slot, i, new) for slot, i, new in legs if slot in ("outbound", "return") and _fits(trip, slot, i) is None]


def _activity_clash(conn, trip: dict, item: dict, ignore_booking: str | None = None) -> str | None:
    """Why an activity cannot be done given the booked travel (None if it fits)."""
    if item.get("kind") != "activity":
        return None
    for slot, leg, _ in _travel_legs(conn, trip, ignore_booking):
        why = _clash(item, slot, leg)
        if why:
            return why
    return None


def _itinerary_clashes(conn, trip: dict, new_items: list[dict], ignore_booking: str | None = None,
                       new_slots: dict[str, str] | None = None) -> dict[str, str]:
    """Timing clashes that the proposed items would create, booked travel and activities included.
    Keyed 'activity>travel' so approval can tell a clash the traveller heard from a new one."""
    new_slots = new_slots or {}
    extra = [(new_slots.get(i["id"]) or _slot(trip, i), i) for i in new_items if _kind_group(i) == "transport"]
    legs = _travel_legs(conn, trip, ignore_booking, extra)
    acts = [(i, False) for i in _confirmed_items(conn, trip["id"])
            if i["kind"] == "activity" and i["booking_id"] != ignore_booking
            and _fits(trip, "activity", i) is None]  # one in the old city needs replacing anyway
    acts += [(i, True) for i in new_items if i["kind"] == "activity"]
    out = {}
    for act, act_new in acts:
        for slot, leg, leg_new in legs:
            if act_new or leg_new:
                why = _clash(act, slot, leg)
                if why:
                    out[f"{act['id']}>{leg['id']}"] = why
    for k, (a, a_new) in enumerate(acts):
        for b, b_new in acts[k + 1:]:
            if (a_new or b_new) and a["id"] != b["id"]:
                why = _act_overlap(a, b)
                if why:
                    out[f"acts:{min(a['id'], b['id'])}>{max(a['id'], b['id'])}"] = why
    for o_slot, o, o_new in legs:
        for r_slot, r, r_new in legs:
            if o_slot == "outbound" and r_slot == "return" and (o_new or r_new):
                why = _leg_conflict(o, r)
                if why:
                    out[f"legs:{r['id']}>{o['id']}"] = why
    return out


def _act_span(i: dict) -> tuple[int, int] | None:
    """(start, end) minutes of an activity, or None when its time is unknown."""
    d = _details(i)
    m = _safe_min(d.get("start_time"))
    if m is None:
        return None
    try:
        dur = max(0, int(d.get("duration_min") or 0))
    except (TypeError, ValueError):
        dur = 0
    start = _d(i["depart_date"]).toordinal() * 1440 + m
    return start, start + dur


def _act_overlap(a: dict, b: dict) -> str | None:
    sa, sb = _act_span(a), _act_span(b)
    if not sa or not sb or not (sa[0] < sb[1] and sb[0] < sa[1]):
        return None
    da, db = _details(a), _details(b)
    return (f"{a['id']} ({a['depart_date']} {da['start_time']}) overlaps {b['id']} "
            f"({b['depart_date']} {db['start_time']}); you cannot do both")


def _refuse_impossible(clashes: dict[str, str]) -> None:
    """A return that leaves before the outbound lands cannot be travelled: refuse, never just warn."""
    for key, why in clashes.items():
        if key.startswith("legs:"):
            raise IfGoError(f"That itinerary is impossible: {why}. Nothing was charged. Pick a return that leaves "
                            "after the outbound lands (compare_options leg='return' lists only those).")


def _refuse_new_clashes(conn, trip: dict, items: list[dict], p: dict, **kw) -> None:
    fresh = _itinerary_clashes(conn, trip, items, **kw)
    _refuse_impossible(fresh)
    unheard = [why for key, why in fresh.items() if key not in set(p.get("clashes") or [])]
    if unheard:
        raise IfGoError(f"Since this was quoted the itinerary changed: {unheard[0]}. Nothing was charged; "
                        "request it again so the traveller hears the new timing.")


def _check_leg(trip: dict, slot: str, b_id: str, new: dict) -> None:
    """A swap keeps its leg: an outbound booking can only become another outbound."""
    if slot not in ("outbound", "return"):
        return
    o, d = (trip["origin"], trip["destination"]) if slot == "outbound" else (trip["destination"], trip["origin"])
    if ((new["origin"] or "").lower(), new["destination"].lower()) != (o.lower(), d.lower()):
        raise IfGoError(f"{new['id']} goes {new['origin']} → {new['destination']}, but {b_id} is the trip's "
                        f"{SLOT_LABEL[slot]} ({o} → {d}). Swap like for like: pick a {o} → {d} option. "
                        "Nothing was charged.")


def _item_fits_route(trip: dict, item: dict) -> bool:
    return _fits(trip, _slot(trip, item).split(":")[0], item) is None


# --------------------------------------------------------------------------
# 6. Search the simulated market (Changes 2, 5)
# --------------------------------------------------------------------------

def _city(name, what: str = "city") -> str:
    if name is None or not str(name).strip():
        raise IfGoError(f"Give a {what}.")
    return market.canonical(name)


def _clean_time(x) -> str | None:
    """'HH:MM' when valid, else None, so malformed data never reaches the listener."""
    return x if isinstance(x, str) and _safe_min(x) is not None else None


def _present(i: dict) -> dict:
    """An inventory row as a short, speakable option."""
    d = _details(i)
    d = {**d, **{k: _clean_time(d.get(k)) for k in ("departure_time", "arrival_time", "start_time") if k in d}}
    base = {"id": i["id"], "kind": i["kind"], "price": _money(i["price"]), "refundable": bool(i["refundable"]),
            "fee_pct": i["cancel_fee_pct"], "seats": i["seats"]}
    if i["kind"] in ("flight", "train"):
        return {**base, "carrier": d.get("carrier") or i["provider"], "origin": i["origin"],
                "destination": i["destination"], "date": i["depart_date"], "departure_time": d.get("departure_time"),
                "arrival_time": d.get("arrival_time"), "duration_min": d.get("duration_min"),
                "stops": d.get("stops"), "fare": d.get("fare")}
    if i["kind"] == "hotel":
        nights = d.get("nights") or max(1, (_d(i["arrive_date"]) - _d(i["depart_date"])).days)
        return {**base, "name": d.get("name") or i["provider"], "city": i["destination"], "area": d.get("area"),
                "tier": d.get("tier"), "rating": d.get("rating"),
                "nightly_price": d.get("nightly_price") or _money(i["price"] / nights), "nights": nights,
                "check_in": i["depart_date"], "check_out": i["arrive_date"]}
    return {**base, "name": d.get("name") or i["provider"], "city": i["destination"], "date": i["depart_date"],
            "category": d.get("category"), "start_time": d.get("start_time"), "duration_min": d.get("duration_min")}


def search_flights(conn, origin: str, destination: str, date: str, include_trains: bool = False) -> list[dict]:
    origin, destination, day = _city(origin, "origin city"), _city(destination, "destination city"), _iso(date)
    if origin.lower() == destination.lower():
        raise IfGoError("Origin and destination are the same city.")
    market.ensure_transport(conn, origin, destination, day)
    kinds = "('flight','train')" if include_trains else "('flight')"
    items = rows(conn.execute(
        f"SELECT * FROM inventory WHERE kind IN {kinds} AND seats>0 AND lower(origin)=lower(?) "
        "AND lower(destination)=lower(?) AND depart_date=? ORDER BY price, id", (origin, destination, day)))
    return [_present(i) for i in items]


def search_stays(conn, city: str, check_in: str, check_out: str, min_rating: float | None = None) -> list[dict]:
    city, ci, co = _city(city), _iso(check_in), _iso(check_out)
    nights = (_d(co) - _d(ci)).days
    if nights <= 0:
        raise IfGoError("check_out must be after check_in.")
    if min_rating is not None and not 0 <= min_rating <= 5:
        raise IfGoError("min_rating must be between 0 and 5.")
    if nights > 30:
        raise IfGoError("Stays can be at most 30 nights.")
    market.ensure_stays(conn, city, ci, co)
    items = rows(conn.execute(
        "SELECT * FROM inventory WHERE kind='hotel' AND seats>0 AND lower(destination)=lower(?) "
        "AND depart_date=? AND arrive_date=? ORDER BY price, id", (city, ci, co)))
    if min_rating:
        items = [i for i in items if (_details(i).get("rating") or 0) >= min_rating]
    return [_present(i) for i in items]


def _interest_categories(interests) -> set[str]:
    if isinstance(interests, str):
        interests = [interests]
    out: set[str] = set()
    for word in interests or []:
        for w in str(word).lower().replace(",", " ").split():
            out |= market.INTEREST_WORDS.get(w, {w.rstrip("s"), w})
    return out


def _matches_interest(item: dict, cats: set[str]) -> bool:
    if not cats:
        return False
    d = _details(item)
    text = f"{d.get('category', '')} {d.get('name', item['provider'])}".lower()
    return (d.get("category") in cats) or any(c in text for c in cats)


def search_activities(conn, city: str, date: str, interest: str | None = None) -> list[dict]:
    city, day = _city(city), _iso(date)
    market.ensure_activities(conn, city, day)
    items = rows(conn.execute(
        "SELECT * FROM inventory WHERE kind='activity' AND seats>0 AND lower(destination)=lower(?) "
        "AND depart_date=? ORDER BY price, id", (city, day)))
    cats = _interest_categories(interest)
    out = [{**_present(i), **({"matches_interest": _matches_interest(i, cats)} if interest else {})} for i in items]
    if interest:
        out.sort(key=lambda o: (not o["matches_interest"], o["price"]))
    return out


# --------------------------------------------------------------------------
# 7. Preferences and comparing options (Change 7)
# --------------------------------------------------------------------------

TIME_BUCKETS = ("morning", "afternoon", "evening")


def _safe_min(hhmm) -> int | None:
    """Minutes after midnight for 'HH:MM', or None when missing or malformed."""
    try:
        return _hhmm_min(hhmm) if hhmm else None
    except (TypeError, ValueError):
        return None


def _time_bucket(hhmm: str | None) -> str | None:
    m = _safe_min(hhmm)
    if m is None:
        return None
    h = m // 60
    return "morning" if 5 <= h < 12 else "afternoon" if 12 <= h < 17 else "evening"


def _trip_out(trip: dict) -> dict:
    return {**trip, "preferences": trip_preferences(trip), "needs_hotel": bool(trip["needs_hotel"])}


def set_preferences(conn, trip_id: str, refundable_only: bool | None = None, departure_time: str | None = None,
                    transport: str | None = None, min_hotel_rating: float | None = None,
                    max_hotel_per_night: float | None = None, interests: list[str] | str | None = None) -> dict:
    t = get_trip(conn, trip_id)
    prefs = trip_preferences(t)
    if refundable_only is not None:
        prefs["refundable_only"] = bool(refundable_only)
    if departure_time is not None:
        v = str(departure_time).strip().lower()
        if v not in TIME_BUCKETS + ("any",):
            raise IfGoError("departure_time must be morning, afternoon, evening or any.")
        prefs.pop("departure_time", None) if v == "any" else prefs.__setitem__("departure_time", v)
    if transport is not None:
        v = str(transport).strip().lower().rstrip("s")
        if v not in ("flight", "train", "any"):
            raise IfGoError("transport must be flight, train or any.")
        prefs.pop("transport", None) if v == "any" else prefs.__setitem__("transport", v)
    if min_hotel_rating is not None:
        try:
            min_hotel_rating = float(min_hotel_rating)
        except (TypeError, ValueError):
            raise IfGoError("min_hotel_rating must be between 0 and 5.") from None
        if not 0 <= min_hotel_rating <= 5:
            raise IfGoError("min_hotel_rating must be between 0 and 5.")
        prefs["min_hotel_rating"] = float(min_hotel_rating)
    if max_hotel_per_night is not None:
        prefs["max_hotel_per_night"] = _amount(max_hotel_per_night, "max_hotel_per_night")
    if interests is not None:
        if isinstance(interests, str):
            interests = [w.strip() for w in interests.replace(" and ", ",").split(",")]
        prefs["interests"] = [str(w).strip().lower() for w in interests if str(w).strip()]
    conn.execute("UPDATE trips SET preferences=? WHERE id=?", (json.dumps(prefs), t["id"]))
    from . import group  # on a group trip these are trip-wide choices: re-merge with each traveller's
    group.rebase_after_set_preferences(conn, t["id"], {k: v for k, v in dict(
        refundable_only=refundable_only, departure_time=departure_time, transport=transport,
        min_hotel_rating=min_hotel_rating, max_hotel_per_night=max_hotel_per_night,
        interests=interests).items() if v is not None})
    return _trip_out(get_trip(conn, t["id"]))


LEGS = ("outbound", "return", "stay", "activities")


def _leg_candidates(conn, trip: dict, leg: str, ignore_booking: str | None = None) -> tuple[list[dict], list[dict]]:
    """(options after hard filters, options before) for one leg; ``ignore_booking`` is a booked leg
    about to be swapped, so it must not narrow the options."""
    prefs = trip_preferences(trip)
    if leg in ("outbound", "return"):
        raw = _raw_candidates(conn, trip, False)[leg]
        other = [(s, i) for s, i, _ in _travel_legs(conn, trip, ignore_booking) if s != leg]
        if other:
            raw = [i for i in raw if not any(_leg_conflict(i, o) if leg == "outbound" else _leg_conflict(o, i)
                                             for _, o in other)]
        return _apply_hard_filters(raw, "transport", prefs), raw
    if leg == "stay":
        if not trip["needs_hotel"]:
            return [], []
        raw = rows(conn.execute(
            "SELECT * FROM inventory WHERE kind='hotel' AND seats>0 AND lower(destination)=lower(?) "
            "AND depart_date<=? AND arrive_date>=? ORDER BY price", (trip["destination"], trip["start_date"], _stay_end(trip))))
        return _apply_hard_filters(raw, "stay", prefs), raw
    booked = {i["id"] for i in _confirmed_items(conn, trip["id"])}
    booked_acts = [i for i in _confirmed_items(conn, trip["id"]) if i["kind"] == "activity"
                   and _fits(trip, "activity", i) is None]
    legs = _travel_legs(conn, trip)  # once, not per activity
    raw = [i for i in rows(conn.execute(
        "SELECT * FROM inventory WHERE kind='activity' AND seats>0 AND lower(destination)=lower(?) "
        "AND depart_date BETWEEN ? AND ? ORDER BY price", (trip["destination"], trip["start_date"], trip["end_date"])))
        if i["id"] not in booked and not any(_clash(i, slot, leg) for slot, leg, _ in legs)
        and not any(_act_overlap(i, b) for b in booked_acts)]
    return _apply_hard_filters(raw, "activity", prefs), raw


def compare_options(conn, trip_id: str, leg: str, top: int = 3) -> dict:
    t = get_trip(conn, trip_id)
    leg = str(leg or "").strip().lower()
    leg = {"activity": "activities", "hotel": "stay", "stays": "stay", "hotels": "stay",
           "outbound_flight": "outbound", "return_flight": "return", "inbound": "return"}.get(leg, leg)
    if leg not in LEGS:
        raise IfGoError("leg must be outbound, return, stay or activities.")
    if top is None:
        top = 3
    if int(top) < 1:
        raise IfGoError("top must be at least 1.")
    top = min(int(top), 20)
    market.ensure_trip(conn, t)
    prefs = trip_preferences(t)
    out = {"trip_id": t["id"], "leg": leg, "preferences": prefs}
    if t["status"] == "cancelled":
        return {**out, "options": [], "recommendation": (
            f"Trip {t['id']} is cancelled, so nothing can be booked on it. Create a new trip with create_trip.")}
    if t["status"] == "dropped":
        return {**out, "options": [], "recommendation": (
            f"Trip {t['id']} was dropped because its condition was rejected. If that was a mistake, correct it "
            "with set_event_status and the trip comes back; otherwise create a new trip with create_trip.")}
    ev = _condition_rejected(conn, t)
    if ev:
        return {**out, "options": [], "recommendation": (
            f"This trip depends on '{ev['description']}', which was rejected, so no new bookings or swaps are "
            "possible. Cancel its bookings with cancel_booking, or correct the event with set_event_status if "
            "that was a mistake.")}
    if leg in ("outbound", "return"):
        _ensure_prior_day(conn, t)  # e.g. a booked early return or a long haul: the day before may still work
    items, before = _leg_candidates(conn, t, leg)
    slot_booking = None
    if leg != "activities":
        slot_booking = next((i for i in _confirmed_items(conn, t["id"]) if _bslot(t, i) == leg), None)
    pair_mates: list[dict] = []
    mine = slot_booking["booking_id"] if slot_booking else None
    if leg in ("outbound", "return") and items:
        other = "return" if leg == "outbound" else "outbound"
        if not any(s == other for s, _, _ in _travel_legs(conn, t)):
            mates, mates_before = _leg_candidates(conn, t, other, mine)
            rt = _relaxed(t)
            tip = _RELAX_TIP if rt and _pairable(conn, rt, leg, _leg_candidates(conn, rt, leg, mine)[0], mine) else ""
            if not mates:
                why = (" with your preferences; relax them with set_preferences" if mates_before else
                       "; change the dates or cities")
                return {**out, "options": [], "recommendation": (
                    f"No {other} matches these dates{why}. A {leg} alone cannot complete the trip, so nothing "
                    "is recommended yet.")}
            if mates:
                ok = [i for i in items if any(not (_leg_conflict(i, m) if leg == "outbound" else _leg_conflict(m, i))
                                              for m in mates)]
                if not ok:
                    return {**out, "options": [], "recommendation": (
                        f"No outbound and return on these dates can be travelled together: none leaves at least "
                        f"{TURNAROUND_MIN // 60} hours between the outbound landing and the return departing. "
                        "Change the dates (a longer trip), or the cities." + tip)}
                items = ok
                pair_mates = mates
    if slot_booking:  # rank only what change_booking can actually swap to
        items = [i for i in items if i["id"] != slot_booking["id"]]
        before = [i for i in before if i["id"] != slot_booking["id"]]
        out["currently_booked"] = {"booking_id": slot_booking["booking_id"], "item_id": slot_booking["id"],
                                   "price_paid": slot_booking["price_paid"]}
    if leg == "stay" and not t["needs_hotel"]:
        msg = "This trip does not need a hotel (needs_hotel is off). Turn it on with update_trip to compare stays."
        if slot_booking:
            msg += f" Your booked stay {slot_booking['id']} is no longer needed: cancel it with cancel_booking."
        return {**out, "options": [], "recommendation": msg}
    if not items and slot_booking and not before:
        broken = next((m for m in misfits(conn, t) if m["booking_id"] == slot_booking["booking_id"]), None)
        if broken:
            return {**out, "options": [], "recommendation": f"Your booked {leg} no longer fits: {broken['reason']} "
                    f"Nothing available fits instead; cancel {slot_booking['booking_id']} with cancel_booking, "
                    "or change the trip dates."}
        return {**out, "options": [], "recommendation": f"Your current booking {slot_booking['id']} is the only "
                                                         f"{leg} option that fits; nothing to swap to."}
    if not items:
        if before:
            active = ", ".join(k.replace("_", " ") for k in ("refundable_only", "transport", "min_hotel_rating") if prefs.get(k))
            msg = (f"No {leg} options match your preferences ({active}); {len(before)} would without them. "
                   "Relax a preference with set_preferences, or change the dates.")
        elif leg == "stay" and not t["needs_hotel"]:
            msg = "This trip does not need a hotel (needs_hotel is off). Turn it on with update_trip to compare stays."
        else:
            msg = f"No {leg} options are available for these dates" + (
                " that fit around the booked travel times." if leg == "activities" else ".")
        return {**out, "options": [], "recommendation": msg}

    trip_left = t["budget_cap"] - _trip_net(conn, t["id"])
    if slot_booking:  # swapping would refund the current item minus its fee
        trip_left += _cancel_split(slot_booking["price_paid"], slot_booking["cancel_fee_pct"])[0]
    conditional = t["status"] == "waiting" or bool(t["condition_event"] and
                                                   (get_event(conn, t["condition_event"]) or {}).get("status") == "pending")
    ref_weight = 20 if conditional or prefs.get("refundable_only") else 10
    cats = _interest_categories(prefs.get("interests"))
    prices = sorted(i["price"] for i in items)
    cheapest = prices[0]

    scored = []
    for i in items:
        # Square root: a 4x price costs half the price points, so preferences can still matter.
        d, reasons = _details(i), []
        score = 45 * (cheapest / i["price"]) ** 0.5 if i["price"] else 45
        if i["price"] == cheapest:
            nxt = next((p for p in prices if p > cheapest), None)
            label = "joint cheapest" if prices.count(cheapest) > 1 else "cheapest"
            reasons.append(label + (f", {_inr(nxt - cheapest)} less than the next" if nxt else ""))
        else:
            reasons.append(f"{_inr(i['price'] - cheapest)} more than the cheapest")
        if i["refundable"]:
            score += ref_weight
            reasons.append(f"refundable, {i['cancel_fee_pct']:.0f}% fee")
        else:
            reasons.append("non-refundable")
        if leg in ("outbound", "return"):
            dep, want = d.get("departure_time"), prefs.get("departure_time")
            if _safe_min(dep) is None:
                dep = None  # malformed time: say nothing rather than "departs x"
            if dep:
                match = want and _time_bucket(dep) == want
                score += 25 if match else (-15 if want else 0)
                reasons.append(f"departs {dep}" + (f", matches your {want} preference" if match else ""))
            if d.get("stops") == 0 and i["kind"] == "flight":
                reasons.append("non-stop")
            elif i["kind"] == "train":
                reasons.append("overnight train" if d.get("overnight") else "train")
        elif leg == "stay":
            rating = d.get("rating")
            if rating:
                score += max(0.0, min(15.0, (rating - 3.5) * 10))
                reasons.append(f"rated {rating}")
            nightly = d.get("nightly_price")
            cap = prefs.get("max_hotel_per_night")
            if nightly and cap and nightly > cap:
                score -= 15
                reasons.append(f"{_inr(nightly)} a night, above your {_inr(cap)} limit")
        else:
            if _matches_interest(i, cats):
                score += 25
                reasons.append(f"{d.get('category', 'activity')}, matches your interests")
            if _clean_time(d.get("start_time")):
                reasons.append(f"{i['depart_date']} at {d['start_time']}")
        if i["seats"] <= 3:
            score -= 10
            reasons.append(f"only {i['seats']} {'rooms' if leg == 'stay' else 'seats'} left")
        if i["price"] <= trip_left + 0.005:
            score += 10
        else:
            reasons.append(f"pushes the trip {_inr(i['price'] - trip_left)} over budget")
        scored.append({**_present(i), "score": int(max(0, min(100, round(score)))), "reasons": reasons})

    scored.sort(key=lambda o: (-o["score"], o["price"], o["id"]))
    best = scored[0]
    cheap = min(scored, key=lambda o: (o["price"], -o["score"]))
    out.update(options=scored[:top], recommendation=_recommend(best, cheap, conditional, prefs, leg))
    if cheap not in scored[:top]:  # the recommendation compares against it, so the listener can look it up
        out["cheapest_option"] = cheap
    if pair_mates:  # opposite leg not booked: say which one each option works with
        other = "return" if leg == "outbound" else "outbound"
        def mate_for(opt_id: str) -> str | None:
            it = next((x for x in items if x["id"] == opt_id), None)
            ok = [m for m in pair_mates if it and (_leg_conflict(it, m) if leg == "outbound" else _leg_conflict(m, it)) is None]
            return min(ok, key=lambda m: (m["price"], m["id"]))["id"] if ok else None
        for o in out["options"] + ([out["cheapest_option"]] if "cheapest_option" in out else []):
            o[f"works_with_{other}"] = mate_for(o["id"])
        best, best_mate = out["options"][0]["id"], out["options"][0].get(f"works_with_{other}")
        other_bk = next((i for i in _confirmed_items(conn, t["id"]) if _bslot(t, i) == other), None)
        if not slot_booking and not other_bk:
            how = f"book them together with book_item([{best}, {best_mate}])"
        else:
            step = lambda bk, it: (f"change_booking({bk['booking_id']}, {it})" if bk else f"book_item([{it}])")
            how = f"use {step(slot_booking, best)}, then {step(other_bk, best_mate)}"
        out["pair_note"] = (f"No {other} that fits is booked. {best} works with {other} {best_mate}: {how}. "
                            f"Or take this leg first and compare the {other} again (it then lists only options "
                            "that fit around it).")
    if leg == "activities":
        have = {s for s, leg_i, _ in _travel_legs(conn, t)
                if _safe_min(_details(leg_i).get("arrival_time" if s == "outbound" else "departure_time")) is not None}
        unchecked = [w for s, w in (("outbound", "arrival"), ("return", "departure")) if s not in have]
        if unchecked:
            out["note"] = (f"Activity times are not checked against your {' or '.join(unchecked)}: no "
                           f"{' or '.join('outbound' if w == 'arrival' else 'return' for w in unchecked)} with a known "
                           "time that fits this trip is booked yet. Book or swap travel first, then compare activities again.")
    if leg in ("outbound", "return") and not prefs.get("transport") and {i["kind"] for i in items} == {"flight", "train"}:
        out["note"] = ("Options include trains. If the traveller wants flights only, call "
                       "set_preferences(transport='flight') and compare again.")
    return out


def _recommend(best: dict, cheap: dict, conditional: bool, prefs: dict, leg: str) -> str:
    def perks(o: dict, vs: dict | None) -> list[str]:
        p = []
        if o["refundable"] and (vs is None or not vs["refundable"]):
            p.append("refundable")
        if any("matches your" in r and "preference" in r for r in o["reasons"]):
            p.append(f"a {prefs.get('departure_time')} departure")
        if o.get("rating") and (vs is None or (vs.get("rating") or 0) < o["rating"]):
            p.append(f"rated {o['rating']}" + (f" against {vs['rating']}" if vs and vs.get("rating") else ""))
        if any("matches your interests" in r for r in o["reasons"]) and (
                vs is None or not any("matches your interests" in r for r in vs["reasons"])):
            p.append("a match for your interests")
        if vs is not None and any(r.startswith("only ") for r in vs["reasons"]) and not any(
                r.startswith("only ") for r in o["reasons"]):
            p.append("not about to sell out")
        return p

    if best["id"] == cheap["id"]:
        extra = perks(best, None)
        return (f"{best['id']} is the pick: the cheapest at {_inr(best['price'])}"
                + (f", and {_join(extra)}" if extra else "") + ".")
    adv = perks(best, cheap) or ["a better overall fit"]
    tail = ", which suits a trip that may still change" if "refundable" in adv and conditional else ""
    return (f"{best['id']} beats the cheapest ({cheap['id']}) by being {_join(adv)} for "
            f"{_inr(best['price'] - cheap['price'])} more{tail}.")


# --------------------------------------------------------------------------
# 8. Item-by-item booking, change of mind (Changes 4, 6)
# --------------------------------------------------------------------------

def book_item(conn, trip_id: str, item_ids: list[str] | str) -> dict:
    if isinstance(item_ids, str):
        item_ids = [x.strip() for x in item_ids.split(",") if x.strip()]
    if not item_ids:
        raise IfGoError("Give at least one item id to book (from search_flights, search_stays or search_activities).")
    return request_booking(conn, trip_id, list(item_ids))


def change_booking(conn, booking_id: str, new_item_id: str) -> dict:
    return request_modification(conn, booking_id, new_item_id)


def cancel_booking(conn, booking_id: str | None = None, trip_id: str | None = None) -> dict:
    return request_cancellation(conn, trip_id=trip_id or None, booking_id=booking_id or None)


def _relaxed(trip: dict) -> dict | None:
    """The trip with its transport preference removed, or None when there is none to relax."""
    prefs = trip_preferences(trip)
    if not prefs.get("transport"):
        return None
    return {**trip, "preferences": json.dumps({**prefs, "transport": None})}


def _pairable(conn, trip: dict, leg: str, items: list[dict], ignore_booking: str | None = None) -> list[dict]:
    """Items for ``leg`` that some opposite-leg candidate (under ``trip``'s preferences) can complete."""
    other = "return" if leg == "outbound" else "outbound"
    mates = _leg_candidates(conn, trip, other, ignore_booking)[0]
    return [x for x in items if any((_leg_conflict(x, m) if leg == "outbound" else _leg_conflict(m, x)) is None
                                    for m in mates)]


_RELAX_TIP = (" A travellable pair exists by another mode: relax the transport preference with set_preferences "
              "and compare again.")


def _pref_hint(trip: dict) -> str:
    mode = trip_preferences(trip).get("transport")
    return (f" by {mode} (your transport preference; relax it with set_preferences to see other modes)"
            if mode else "")


def _inv_by_id(items: list[dict], item_id: str | None) -> dict | None:
    return next((x for x in items if x["id"] == item_id), None) if item_id else None


def _affected_bookings(conn, old: dict, trip: dict) -> list[dict]:
    """Bookings that no longer fit ``trip`` (after the change from ``old``), each with replacements that
    can be applied in order: transport first, as a travellable pair; activities checked against it."""
    confirmed = _confirmed_items(conn, trip["id"])
    # besides date/city misfits, repair an impossible flight pair; an activity clash the traveller already
    # heard at quote time is flagged by the summary, not re-listed by every unrelated update
    still_bad = {m["booking_id"]: m["reason"] for m in misfits(conn, trip) if m["reason"].startswith("Impossible")}
    bad = []
    for i in confirmed:
        slot = _bslot(old, i).split(":")[0]  # the slot it was booked into, never re-derived from new cities
        why = _fits(trip, slot, i)
        reason = f"{i['id']} {why}." if why else still_bad.get(i["booking_id"])
        if reason:
            bad.append((i, slot, reason))
    group_order = {"transport": 0, "stay": 1, "activity": 2}
    bad.sort(key=lambda x: group_order.get(_kind_group(x[0]), 3))

    entries: dict[str, dict] = {}
    for i, slot, reason in bad:
        if _kind_group(i) == "transport":
            entries[i["booking_id"]] = {"item": i, "slot": slot, "reason": reason,
                                        "fitting": _replacements(conn, trip, slot, i, any_mode=True)}
    legs = {e["slot"]: e for e in entries.values() if e["slot"] in ("outbound", "return")}
    picks: dict[str, dict] = {}
    pair_note = None
    planned: list[tuple[str, dict]] = []

    def same_kind_first(pick: dict, rest: list[dict], old_item: dict) -> list[dict]:
        """The pick, then (spec) only same-kind alternatives when the pick kept the booked mode."""
        rest = [x for x in rest if x["id"] != pick["id"]]
        if pick["kind"] == old_item["kind"]:
            rest = [x for x in rest if x["kind"] == old_item["kind"]]
        return [pick] + rest

    def no_pair_reason(o_fit, r_fit, relaxed_pairs: bool) -> str:
        if relaxed_pairs:
            return (f"No outbound and return by {trip_preferences(trip).get('transport')} can be travelled "
                    "together on these dates, but other modes can: relax the transport preference with "
                    "set_preferences, then compare_options for each leg; swap a booked leg with change_booking and "
                    "add a missing one with book_item. Or cancel these bookings.")
        if not o_fit or not r_fit:
            return (f"No {'outbound' if not o_fit else 'return'} that fits is available on these dates"
                    f"{_pref_hint(trip)}. Change the dates, or cancel these bookings.")
        return (f"No outbound and return on these dates can be travelled together: none leaves at least "
                f"{TURNAROUND_MIN // 60} hours between the outbound landing and the return departing. "
                "Change the dates, or cancel these bookings.")

    def compatible(o, r) -> bool:
        return _leg_conflict(o, r) is None

    if len(legs) == 2:
        # both legs change: choose a travellable pair, keeping the booked modes where possible
        lo, lr = legs["outbound"], legs["return"]
        o_fit, r_fit = lo["fitting"], lr["fitting"]
        pairs = [(o, r) for o in o_fit for r in r_fit if compatible(o, r)]
        if pairs:
            o, r = min(pairs, key=lambda p: (-(p[0]["kind"] == lo["item"]["kind"]) - (p[1]["kind"] == lr["item"]["kind"]),
                                             p[0]["price"] + p[1]["price"], p[0]["id"], p[1]["id"]))
            picks = {"outbound": o, "return": r}
            lo["fitting"] = same_kind_first(o, [x for x in o_fit if compatible(x, r)], lo["item"])
            lr["fitting"] = same_kind_first(r, [x for x in r_fit if compatible(o, x)], lr["item"])
        else:
            relaxed = bool(trip_preferences(trip).get("transport")) and any(
                compatible(o, r) for o in _replacements(conn, trip, "outbound", lo["item"], any_mode=True, relax_mode=True)
                for r in _replacements(conn, trip, "return", lr["item"], any_mode=True, relax_mode=True))
            pair_note = no_pair_reason(o_fit, r_fit, relaxed)
            lo["fitting"] = lr["fitting"] = []
    else:
        for e in legs.values():
            fit = e["fitting"]
            other = "return" if e["slot"] == "outbound" else "outbound"
            if fit and not any(s == other for s, _, _ in _travel_legs(conn, trip)):
                # the opposite leg is not booked (or no longer fits): only suggest a leg it can complete
                mates = _leg_candidates(conn, trip, other)[0]
                ok = [x for x in fit if any(compatible(x, m) if e["slot"] == "outbound" else compatible(m, x)
                                            for m in mates)]
                if not ok:
                    rt = _relaxed(trip)
                    relaxed = bool(rt) and bool(_pairable(conn, rt, e["slot"], _replacements(
                        conn, trip, e["slot"], e["item"], any_mode=True, relax_mode=True)))
                    pair_note = no_pair_reason(fit if e["slot"] == "outbound" else mates,
                                               mates if e["slot"] == "outbound" else fit, relaxed)
                fit = ok
            booked_other = next(((s, l) for s, l, _ in _travel_legs(conn, trip) if s == other), None)
            if not fit and booked_other:
                # the booked opposite leg blocks every option: find a pair that replaces both
                ob = booked_other[1]
                mine_opts = _replacements(conn, trip, e["slot"], e["item"], any_mode=True, ignore_other=True)
                theirs = [x for x in _leg_candidates(conn, trip, other, ob["booking_id"])[0] if x["id"] != ob["id"]]
                pairs = [(a, b) for a in mine_opts for b in theirs
                         if (compatible(a, b) if e["slot"] == "outbound" else compatible(b, a))]
                if pairs:
                    a, b = min(pairs, key=lambda p: (p[0]["price"] + p[1]["price"], p[0]["id"], p[1]["id"]))
                    planned += [(other, b), (e["slot"], a)]  # activities must fit the legs it tells them to take
                    pair_note = (f"No {e['slot']} works with your booked {other} {ob['id']}. Swap the {other} "
                                 f"first: change_booking({ob['booking_id']}, {b['id']}), then "
                                 f"change_booking({e['item']['booking_id']}, {a['id']}).")
            if fit:
                same = [x for x in fit if x["kind"] == e["item"]["kind"]]
                e["fitting"] = same or fit
                picks[e["slot"]] = e["fitting"][0]
            else:
                e["fitting"] = []
    # closest matches for transport, chosen so the two closest legs also work together
    t_closest: dict[str, str | None] = {}
    if "outbound" in legs and legs["outbound"]["fitting"]:
        oc = _inv_by_id(legs["outbound"]["fitting"], _closest(legs["outbound"]["item"], legs["outbound"]["fitting"]))
        t_closest["outbound"] = oc["id"] if oc else None
    if "return" in legs and legs["return"]["fitting"]:
        oc_item = _inv_by_id(legs["outbound"]["fitting"], t_closest.get("outbound")) if "outbound" in legs else None
        pool = [x for x in legs["return"]["fitting"] if not oc_item or not _leg_conflict(oc_item, x)]
        if not pool and oc_item:  # fall back: pair the closest outbound's slot with the first choice
            t_closest["outbound"] = picks["outbound"]["id"] if "outbound" in picks else None
            pool = legs["return"]["fitting"]
        t_closest["return"] = _closest(legs["return"]["item"], pool) if pool else None
    extra = [(slot, it) for slot, it in picks.items()] + planned
    for slot, cid in t_closest.items():
        it = _inv_by_id(legs[slot]["fitting"], cid)
        if it and it["id"] != picks.get(slot, {}).get("id"):
            extra.append((slot, it))  # activity suggestions must fit whichever leg is taken

    # Pass 1: each booking gets its own first choice, so applying them in order never collides.
    rows_ = []
    firsts: set[str] = set()
    for i, slot, reason in bad:
        e = entries.get(i["booking_id"])
        fitting = e["fitting"] if e else _replacements(conn, trip, slot, i, extra)
        fresh = [r for r in fitting if r["id"] not in firsts]
        reps = fresh[:3]
        if reps:
            firsts.add(reps[0]["id"])
        rows_.append((i, slot, reason, fitting, fresh, reps))
    # Pass 2: closest matches never take another booking's first choice or closest match.
    out, closests = [], set()
    for i, slot, reason, fitting, fresh, reps in rows_:
        own = reps[0]["id"] if reps else None
        pool = [r for r in fresh if r["id"] == own or (r["id"] not in firsts and r["id"] not in closests)]
        if i["booking_id"] in entries and slot in t_closest:
            closest = t_closest[slot] if any(r["id"] == t_closest[slot] for r in pool) else own
        else:
            closest = _closest(i, pool) if pool else None
        if closest:
            closests.add(closest)
        entry = {
            "booking_id": i["booking_id"], "inventory_id": i["id"], "slot": slot,
            "reason": reason, "price_paid": i["price_paid"],
            "replacements": [r["id"] for r in reps],
            "closest_match": closest,
            "replacement_details": [_brief(r) for r in reps],
            "closest_match_details": next((_brief(r) for r in pool if r["id"] == closest), None),
        }
        if pair_note and slot in ("outbound", "return"):
            entry["note"] = pair_note
        elif not reps:
            entry["note"] = ("No distinct replacement is left for this booking; cancel it with cancel_booking."
                             if fitting else f"Nothing that fits is available{_pref_hint(trip) if _kind_group(i) == 'transport' else ''}; "
                                             "cancel it with cancel_booking, or change the dates.")
        out.append(entry)
    return out


def _replacements(conn, trip: dict, slot: str, old: dict, extra_legs: list[tuple[str, dict]] = (),
                  any_mode: bool = False, relax_mode: bool = False, ignore_other: bool = False) -> list[dict]:
    """Every item of the same kind that fits the slot on the new trip, cheapest first."""
    exclude = {i["id"] for i in _confirmed_items(conn, trip["id"])}
    prefs = trip_preferences(trip)
    if relax_mode:
        prefs = {**prefs, "transport": None}
    group = _kind_group(old)
    if group == "activity":
        items = rows(conn.execute(
            "SELECT * FROM inventory WHERE kind='activity' AND seats>0 AND lower(destination)=lower(?) "
            "AND depart_date BETWEEN ? AND ? ORDER BY price, id", (trip["destination"], trip["start_date"], trip["end_date"])))
    elif group == "stay":
        if not trip["needs_hotel"]:
            return []
        items = rows(conn.execute(
            "SELECT * FROM inventory WHERE kind='hotel' AND seats>0 AND lower(destination)=lower(?) "
            "AND depart_date<=? AND arrive_date>=? ORDER BY price, id",
            (trip["destination"], trip["start_date"], _stay_end(trip))))
    else:
        o, d = (trip["origin"], trip["destination"]) if slot == "outbound" else (trip["destination"], trip["origin"])
        lo = str(_d(trip["start_date"]) - timedelta(days=1)) if slot == "outbound" else trip["end_date"]
        hi = trip["start_date"] if slot == "outbound" else trip["end_date"]
        arr_lo = trip["start_date"] if slot == "outbound" else trip["end_date"]
        arr_hi = trip["end_date"] if slot == "outbound" else "9999-12-31"
        items = rows(conn.execute(
            "SELECT * FROM inventory WHERE kind IN ('flight','train') AND seats>0 AND lower(origin)=lower(?) "
            "AND lower(destination)=lower(?) AND depart_date BETWEEN ? AND ? AND arrive_date BETWEEN ? AND ? "
            "ORDER BY price, id", (o, d, lo, hi, arr_lo, arr_hi)))
    items = _apply_hard_filters([i for i in items if i["id"] not in exclude], group, prefs)
    if group == "transport":
        other = [] if ignore_other else [(s, i) for s, i, _ in _travel_legs(conn, trip, old.get("booking_id")) if s != slot]
        items = [i for i in items if not any(_leg_conflict(i, o) if slot == "outbound" else _leg_conflict(o, i)
                                             for _, o in other)]
        if not any_mode:  # same kind first (spec); another mode only when nothing of the same kind fits
            items = [i for i in items if i["kind"] == old["kind"]] or items
    if group == "activity":
        legs = _travel_legs(conn, trip, old.get("booking_id"), extra_legs)
        if extra_legs:  # a proposed replacement leg supersedes the booked one in the same slot
            new_slots = {s for s, _ in extra_legs}
            legs = [(s, l, n) for s, l, n in legs if n or s not in new_slots]
        items = [i for i in items if not any(_clash(i, slot, leg) for slot, leg, _ in legs)]
        others = [b for b in _confirmed_items(conn, trip["id"]) if b["kind"] == "activity"
                  and b["booking_id"] != old.get("booking_id") and _fits(trip, "activity", b) is None]
        items = [i for i in items if not any(_act_overlap(i, b) for b in others)]
    return items


def _brief(r: dict) -> dict:
    return {"id": r["id"], "price": r["price"], "refundable": bool(r["refundable"]),
            **{k: v for k, v in _present(r).items()
               if k in ("carrier", "name", "tier", "departure_time", "date", "rating", "start_time")}}


def _closest(old: dict, reps: list[dict]) -> str | None:
    """The replacement most like what was booked: same hotel tier / nearest departure time / same category."""
    if not reps:
        return None
    od = _details(old)

    def distance(r: dict) -> tuple:
        rd = _details(r)
        if old["kind"] == "hotel":
            return (rd.get("tier") != od.get("tier"), abs((rd.get("rating") or 0) - (od.get("rating") or 0)), r["price"])
        if old["kind"] == "activity":
            return (rd.get("category") != od.get("category"), rd.get("name") != od.get("name"), r["price"])
        def minutes(x):
            m = _safe_min(x)
            return 720 if m is None else m  # unknown time: treat as midday, then price decides
        return (abs(minutes(rd.get("departure_time")) - minutes(od.get("departure_time"))), r["price"])
    return min(reps, key=distance)["id"]


def update_trip(conn, trip_id: str, start_date: str | None = None, end_date: str | None = None,
                origin: str | None = None, destination: str | None = None, budget_cap: float | None = None,
                title: str | None = None, needs_hotel: bool | None = None) -> dict:
    with _tx(conn):  # read, validate, write and budget delta under one lock (no lost updates)
        return _update_trip_tx(conn, trip_id, start_date, end_date, origin, destination, budget_cap, title,
                               needs_hotel)


def _update_trip_tx(conn, trip_id, start_date, end_date, origin, destination, budget_cap, title,
                    needs_hotel) -> dict:
    old = get_trip(conn, trip_id)
    if old["status"] in ("cancelled", "dropped"):
        raise IfGoError(f"Trip {old['id']} was dropped because its condition was rejected. If that was a mistake, "
                        "correct it with set_event_status and the trip comes back; otherwise create a new trip."
                        if old["status"] == "dropped" else f"Trip {old['id']} is {old['status']}; create a new trip instead.")
    new = dict(old)
    if start_date is not None:
        new["start_date"] = _iso(start_date)
    if end_date is not None:
        new["end_date"] = _iso(end_date)
    if _d(new["end_date"]) < _d(new["start_date"]):
        raise IfGoError(f"end_date {new['end_date']} is before start_date {new['start_date']}. Nothing was changed.")
    if (_d(new["end_date"]) - _d(new["start_date"])).days > 60:
        raise IfGoError("Trips can be at most 60 days long. Nothing was changed.")
    if origin is not None:
        new["origin"] = _city(origin, "origin city")
    if destination is not None:
        new["destination"] = _city(destination, "destination city")
    if new["origin"].lower() == new["destination"].lower():
        raise IfGoError("Origin and destination are the same city. Nothing was changed.")
    if budget_cap is not None:
        new["budget_cap"] = _amount(budget_cap, "budget_cap")
    if title is not None and str(title).strip():
        new["title"] = str(title).strip()
    if needs_hotel is not None:
        new["needs_hotel"] = int(bool(needs_hotel))

    changed = [k for k in ("start_date", "end_date", "origin", "destination", "budget_cap", "title", "needs_hotel")
               if new[k] != old[k]]
    if not changed:
        raise IfGoError(f"Nothing to change on {old['id']}: give a new start_date, end_date, origin, destination, "
                        "budget_cap, title or needs_hotel.")
    conn.execute("UPDATE trips SET start_date=?, end_date=?, origin=?, destination=?, budget_cap=?, title=?, "
                 "needs_hotel=? WHERE id=?", (new["start_date"], new["end_date"], new["origin"],
                                              new["destination"], new["budget_cap"], new["title"],
                                              new["needs_hotel"], old["id"]))
    _adjust_auto_budget(conn, new["budget_cap"] - old["budget_cap"])
    trip = get_trip(conn, old["id"])
    market.ensure_trip(conn, trip)

    _ensure_prior_day(conn, trip)
    affected = _affected_bookings(conn, old, trip)
    ev = _condition_rejected(conn, trip)
    if ev:  # no paid swaps while the condition is rejected
        for a in affected:
            a.update(replacements=[], replacement_details=[], closest_match=None, closest_match_details=None,
                     note=f"'{ev['description']}' was rejected, so this booking cannot be swapped: cancel it with "
                          "cancel_booking, or correct the event with set_event_status if that was a mistake.")
    return {"trip": _trip_out(trip), "changed": changed, "affected_bookings": affected,
            "budget": {**budget_summary(conn), "budget_mode": budget_mode(conn)},
            "next_step": ("The trip's condition was rejected: cancel the affected bookings with cancel_booking, or "
                          "correct the event with set_event_status." if affected and _condition_rejected(conn, trip) else
                          "Use change_booking for each affected booking, or cancel_booking. replacements are "
                          "cheapest first; closest_match keeps the same hotel tier, departure time or activity."
                          if affected else "No bookings are affected; nothing else to do."
                          if changed else "Nothing was changed: give at least one field to update.")}


# --------------------------------------------------------------------------
# 9. Trip summary: the every-rupee check (Change 8)
# --------------------------------------------------------------------------

def _date_range(a: str, b: str) -> str:
    da, db = _d(a), _d(b)
    if (da.year, da.month) == (db.year, db.month):
        return f"{da.day}–{db.day} {db:%b}" if da != db else f"{da.day} {da:%b}"
    return f"{da.day} {da:%b}–{db.day} {db:%b}"


def trip_summary(conn, trip_id: str) -> dict:
    t = get_trip(conn, trip_id)
    tid = t["id"]
    confirmed = _confirmed_items(conn, tid)

    # itinerary, one entry per day in time order
    entries = []
    for i in confirmed:
        d, slot = _details(i), _bslot(t, i)
        d = {**d, **{k: _clean_time(d.get(k)) for k in ("departure_time", "arrival_time", "start_time",
                                                         "check_in_time", "check_out_time") if k in d}}
        if _kind_group(i) == "transport":
            mode = "Fly" if i["kind"] == "flight" else "Train"
            dep = d.get("departure_time")
            what = (f"{mode} {i['origin']} → {i['destination']} ({'outbound' if slot == 'outbound' else 'return'}), "
                    f"{d.get('carrier') or i['provider']}" + (f", departs {dep}" if dep else "")
                    + (f", arrives {d['arrival_time']}" if d.get("arrival_time") else "")
                    + (f" on {_d(i['arrive_date']):%a %d %b}" if i["arrive_date"] != i["depart_date"] else ""))
            entries.append((i["depart_date"], dep, what, i))
        elif i["kind"] == "hotel":
            name = d.get("name") or i["provider"]
            nights = (_d(i["arrive_date"]) - _d(i["depart_date"])).days
            entries.append((i["depart_date"], d.get("check_in_time") or "14:00",
                            f"Check in: {name}" + (f", {d['area']}" if d.get("area") else "") + f" ({nights} nights)", i))
            entries.append((i["arrive_date"], d.get("check_out_time") or "11:00", f"Check out: {name}", i))
        else:
            entries.append((i["depart_date"], d.get("start_time"),
                            f"{d.get('name') or i['provider']}" + (f" ({d['category']})" if d.get("category") else ""), i))
    entries.sort(key=lambda e: (e[0], e[1] or "99:99"))  # unknown times go last in the day
    start, end = _d(t["start_date"]), _d(t["end_date"])
    days = {str(start + timedelta(days=k)) for k in range((end - start).days + 1)} | {e[0] for e in entries}
    by_day: dict[str, dict] = {day: {"date": day, "day": f"{_d(day):%a %d %b}", "items": []} for day in sorted(days)}
    for day, time, what, i in entries:
        by_day[day]["items"].append({"time": time, "what": what, "booking_id": i["booking_id"],
                                     "item_id": i["id"], "price": i["price_paid"]})
    itinerary = list(by_day.values())

    bad = misfits(conn, t)
    bad_ids = {m["booking_id"] for m in bad}
    missing = missing_slots(conn, t)
    held = {_bslot(t, i).split(":")[0] for i in confirmed if i["booking_id"] in bad_ids}
    missing_text = [({"outbound": "No outbound travel that fits", "return": "No return that fits",
                      "stay": "No stay that fits"} if m in held else
                     {"outbound": "No outbound travel booked yet", "return": "No return booked yet",
                      "stay": "No stay booked yet"})[m] for m in missing]

    def total(kind: str) -> float:
        return _money(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE trip_id=? AND entry_type=?",
                                   (tid, kind)).fetchone()[0])
    charges, refunds, fees = total("charge"), -total("refund"), total("fee")
    net = _trip_net(conn, tid)
    remaining = _money(t["budget_cap"] - net)
    holds = abs(charges - refunds + fees - net) < 0.01
    money = {"charges": charges, "refunds": refunds, "fees": fees, "net_spent": net,
             "trip_budget": t["budget_cap"], "remaining": remaining, "within_budget": net <= t["budget_cap"] + 0.005,
             "equation": f"{_inr(charges)} charges − {_inr(refunds)} refunds + {_inr(fees)} fees = {_inr(net)} net spent",
             "equation_holds": holds, "overall": {**budget_summary(conn), "budget_mode": budget_mode(conn)}}

    past = rows(conn.execute(
        "SELECT b.id AS booking_id, b.inventory_id AS item_id, b.status, b.price_paid, b.refund, b.fee, b.updated_at "
        "FROM bookings b WHERE b.trip_id=? AND b.status IN ('cancelled','replaced') ORDER BY b.id", (tid,)))
    booking_ids = {r[0] for r in conn.execute("SELECT id FROM bookings WHERE trip_id=?", (tid,))}
    pending = []
    for a in rows(conn.execute("SELECT token, action, summary, amount, payload FROM authorizations "
                               "WHERE status='pending' ORDER BY created_at")):
        p = json.loads(a.pop("payload"))
        if p.get("trip_id") == tid or p.get("booking_id") in booking_ids:
            pending.append(a)
    rec = reconcile(conn)

    # headline the assistant can read out
    parts = []
    fitting = [i for i in confirmed if i["booking_id"] not in bad_ids]
    legs = {_bslot(t, i): i for i in fitting if _kind_group(i) == "transport"}
    if "outbound" in legs and "return" in legs:
        kinds = {legs["outbound"]["kind"], legs["return"]["kind"]}
        parts.append("flights" if kinds == {"flight"} else "trains" if kinds == {"train"} else "travel both ways")
    elif legs:
        (slot, i), = legs.items()
        parts.append(f"{slot} {i['kind']}")
    if any(i["kind"] == "hotel" for i in fitting):
        parts.append("stay")
    n_act = sum(1 for i in fitting if i["kind"] == "activity")
    if n_act:
        parts.append(f"{n_act} activit{'y' if n_act == 1 else 'ies'}")
    booked = (f"{_join(parts)} booked" if parts else
              "no confirmed booking fits the updated trip" if bad else "nothing booked yet")
    booked = booked[0].upper() + booked[1:]
    money_line = (f"{_inr(net)} spent of {_inr(t['budget_cap'])}; {_inr(remaining)} left."
                  if remaining >= 0 else f"{_inr(net)} spent of {_inr(t['budget_cap'])}; {_inr(-remaining)} over budget.")
    books = "Books balance." if holds and rec["balanced"] else "Books do NOT balance; check reconcile."
    headline = f"{t['destination']}, {_date_range(t['start_date'], t['end_date'])}: {booked}. {money_line} {books}"
    if bad:
        headline += (f" {len(bad)} booking(s) no longer fit the trip ("
                     + ", ".join(m["booking_id"] for m in bad) + ("); cancel them (the trip's condition was "
                                                                   "rejected, so they cannot be swapped)."
                                                                   if _condition_rejected(conn, t) else
                                                                   "); change or cancel them."))
    if pending:
        headline += f" {len(pending)} action(s) waiting for approval."
    return {"trip_id": tid, "title": t["title"], "status": t["status"], "headline": headline,
            "itinerary": itinerary, "missing": missing_text, "needs_changing": bad, "money": money, "cancelled_or_changed": past,
            "reconciled": rec, "pending_approvals": pending, "group": _group_section(conn, t)}


def _group_section(conn, t: dict) -> dict | None:
    from . import group
    return group.group_section(conn, t)
