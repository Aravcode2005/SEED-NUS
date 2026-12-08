"""Group travel for IF/GO: travellers with their own preferences, cost splitting
and email confirmations (the SEED brief's stretch goals).

Travellers live in the trip's preferences JSON under "travellers"; the trip-wide
choices made with set_preferences live under "group_base" once a group exists.
The ranking keys compare_options already reads (refundable_only, transport,
departure_time, min_hotel_rating, max_hotel_per_night, interests) are always
the merge of the base and every traveller, so ranking follows the group with
no change to the engine.

Splits are computed from the ledger (charges - refunds + fees), in whole paise,
so the shares always add up exactly to what the trip really cost.

Email goes out over SMTP when IFGO_SMTP_HOST is set; otherwise it is kept in
the outbox and reported as simulated. Every message is recorded either way.
"""
from __future__ import annotations

import json
import os
import re
import smtplib
import ssl
from collections import Counter
from email.message import EmailMessage

from . import engine
from .db import row, rows
from .engine import IfGoError, _inr, _tx, get_trip, trip_preferences

PREF_KEYS = ("refundable_only", "transport", "departure_time", "min_hotel_rating", "max_hotel_per_night", "interests")
MAX_TRAVELLERS = 12
MAX_RECIPIENTS = 12
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$")


# ------------------------------------------------------------------ helpers
def _name(name) -> str:
    n = " ".join(str(name or "").split())
    if not n:
        raise IfGoError("Each traveller needs a name, e.g. 'Asha'.")
    if len(n) > 40:
        raise IfGoError("A traveller's name can be at most 40 characters.")
    return n


def _email(addr) -> str:
    a = str(addr or "").strip()
    if not EMAIL_RE.match(a) or len(a) > 254:
        raise IfGoError(f"{addr!r} is not a valid email address (expected name@example.com).")
    return a


def _weight(x, who: str) -> float:
    try:
        w = float(x)
    except (TypeError, ValueError):
        raise IfGoError(f"The share for {who} must be a number such as 1 or 2.") from None
    if not (0 < w <= 100):
        raise IfGoError(f"The share for {who} must be more than 0 and at most 100.")
    return w


def travellers(trip: dict) -> list[dict]:
    t = trip_preferences(trip).get("travellers")
    return t if isinstance(t, list) else []


def _own_prefs(conn, trip_id: str, refundable_only=None, departure_time=None, transport=None,
               min_hotel_rating=None, max_hotel_per_night=None, interests=None) -> dict:
    """Validate one traveller's preferences with the engine's own rules (one source of truth).

    Runs set_preferences on the trip inside a savepoint that is always undone, and reads back
    the cleaned values; the trip itself is never changed here."""
    given = dict(refundable_only=refundable_only, departure_time=departure_time, transport=transport,
                 min_hotel_rating=min_hotel_rating, max_hotel_per_night=max_hotel_per_night, interests=interests)
    if all(v is None for v in given.values()):
        return {}

    class _Undo(Exception):
        pass
    cleaned: dict = {}
    try:
        with _tx(conn):
            conn.execute("UPDATE trips SET preferences='{}' WHERE id=?", (trip_id,))
            out = engine.set_preferences(conn, trip_id, **given)
            cleaned = {k: v for k, v in out["preferences"].items() if k in PREF_KEYS}
            raise _Undo
    except _Undo:
        pass
    if given["refundable_only"] is False:
        cleaned["refundable_only"] = False
    return cleaned


def merge(base: dict, group: list[dict]) -> tuple[dict, list[str]]:
    """Combine the trip-wide choices and every traveller's preferences into one set.

    Returns (merged preferences, plain sentences explaining each decision)."""
    sources = [("the group", base)] + [(t["name"], t.get("prefs") or {}) for t in group]
    merged: dict = {}
    notes: list[str] = []

    need_ref = [who for who, p in sources if p.get("refundable_only")]
    if need_ref:
        merged["refundable_only"] = True
        notes.append(f"Refundable options only, because {_names(need_ref)} asked for refundable.")

    want = {}
    for who, p in sources:
        if p.get("transport") in ("flight", "train"):
            want.setdefault(p["transport"], []).append(who)
    if len(want) == 1:
        (mode, who), = want.items()
        merged["transport"] = mode
        notes.append(f"Travel by {mode}, as {_names(who)} prefer{'s' if len(who) == 1 else ''}.")
    elif len(want) > 1:
        notes.append("Flights and trains are both kept, because "
                     + " and ".join(f"{_names(w)} prefer{'s' if len(w) == 1 else ''} {m}s" for m, w in want.items()) + ".")

    votes = Counter(p["departure_time"] for _, p in sources if p.get("departure_time"))
    if votes:
        top = votes.most_common()
        if len(top) == 1 or top[0][1] > top[1][1]:
            merged["departure_time"] = top[0][0]
            notes.append(f"{top[0][0].capitalize()} departures rank first ({top[0][1]} of {sum(votes.values())} "
                         f"who said a time).")
        else:
            tied = [t for t, n in top if n == top[0][1]]
            notes.append(f"No departure time is favoured: the group is split between {_names(tied)}.")

    ratings = [(p["min_hotel_rating"], who) for who, p in sources if p.get("min_hotel_rating")]
    if ratings:
        r, who = max(ratings)
        merged["min_hotel_rating"] = r
        notes.append(f"Stays rated {r:g}+ only, the highest minimum anyone set ({who}).")

    caps = [(p["max_hotel_per_night"], who) for who, p in sources if p.get("max_hotel_per_night")]
    if caps:
        c, who = min(caps)
        merged["max_hotel_per_night"] = c
        notes.append(f"Stays up to {_inr(c)} a night rank best, the lowest limit anyone set ({who}).")

    count: Counter = Counter()
    order: list[str] = []
    for _, p in sources:
        for i in p.get("interests") or []:
            if i not in count:
                order.append(i)
            count[i] += 1
    if count:
        merged["interests"] = sorted(order, key=lambda i: (-count[i], order.index(i)))
        shared = [i for i in merged["interests"] if count[i] > 1]
        notes.append("Activities favour " + ", ".join(merged["interests"])
                     + (f" ({_names(shared)} shared by more than one person)." if shared else "."))
    return merged, notes


def _names(xs: list[str]) -> str:
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _save(conn, trip: dict, base: dict, group: list[dict]) -> tuple[dict, list[str]]:
    prefs = trip_preferences(trip)
    merged, notes = merge(base, group)
    out = {k: v for k, v in prefs.items() if k not in PREF_KEYS}
    out.update(merged)
    if group:
        out["travellers"], out["group_base"] = group, base
    else:  # last traveller removed: the trip-wide choices become the trip's own preferences again
        out.pop("travellers", None)
        out.pop("group_base", None)
        out.update(base)
    conn.execute("UPDATE trips SET preferences=? WHERE id=?", (json.dumps(out), trip["id"]))
    return merged, notes


def _base(trip: dict) -> dict:
    prefs = trip_preferences(trip)
    if "group_base" in prefs and isinstance(prefs["group_base"], dict):
        return prefs["group_base"]
    return {k: v for k, v in prefs.items() if k in PREF_KEYS}  # first traveller: solo choices become the base


def _group_out(conn, trip_id: str, notes: list[str], merged: dict, headline: str) -> dict:
    t = get_trip(conn, trip_id)
    group = travellers(t)
    return {"trip_id": t["id"], "headline": headline,
            "travellers": [{"name": g["name"], "email": g.get("email"), "share": g.get("share", 1),
                            "preferences": g.get("prefs") or {}} for g in group],
            "group_preferences": merged, "how_merged": notes}


# ------------------------------------------------------------------ travellers
def add_traveller(conn, trip_id: str, name: str, email: str | None = None, share: float | None = None,
                  refundable_only: bool | None = None, departure_time: str | None = None,
                  transport: str | None = None, min_hotel_rating: float | None = None,
                  max_hotel_per_night: float | None = None, interests: list[str] | str | None = None) -> dict:
    t = get_trip(conn, trip_id)
    n = _name(name)
    em = _email(email) if email not in (None, "") else None
    w = _weight(share, n) if share is not None else None
    with _tx(conn):
        own = _own_prefs(conn, t["id"], refundable_only, departure_time, transport, min_hotel_rating,
                         max_hotel_per_night, interests)
        t = get_trip(conn, t["id"])
        base, group = _base(t), [dict(g) for g in travellers(t)]
        existing = next((g for g in group if g["name"].lower() == n.lower()), None)
        if existing:
            existing["prefs"] = {**(existing.get("prefs") or {}), **own}
            if em:
                existing["email"] = em
            if w is not None:
                existing["share"] = w
            verb = "Updated"
        else:
            if len(group) >= MAX_TRAVELLERS:
                raise IfGoError(f"A trip can have at most {MAX_TRAVELLERS} travellers.")
            group.append({"name": n, "email": em, "share": w if w is not None else 1, "prefs": own})
            verb = "Added"
        merged, notes = _save(conn, t, base, group)
    who = existing["name"] if existing else n
    headline = (f"{verb} {who}. The trip now has {len(group)} traveller{'s' if len(group) != 1 else ''}: "
                f"{_names([g['name'] for g in group])}." + (f" {notes[0]}" if notes else ""))
    return _group_out(conn, t["id"], notes, merged, headline)


def remove_traveller(conn, trip_id: str, name: str) -> dict:
    t = get_trip(conn, trip_id)
    n = _name(name)
    group = travellers(t)
    keep = [g for g in group if g["name"].lower() != n.lower()]
    if len(keep) == len(group):
        known = _names([g["name"] for g in group]) if group else "nobody yet"
        raise IfGoError(f"No traveller called {n!r} on this trip. Travellers: {known}.")
    with _tx(conn):
        merged, notes = _save(conn, t, _base(t), keep)
    headline = (f"Removed {n}. " + (f"Travellers now: {_names([g['name'] for g in keep])}." if keep
                                    else "No travellers left; the trip keeps its own preferences."))
    return _group_out(conn, t["id"], notes, merged, headline)


def rebase_after_set_preferences(conn, trip_id: str, changed: dict) -> None:
    """set_preferences on a group trip changes the trip-wide choices, then re-merges the group."""
    t = get_trip(conn, trip_id)
    if not travellers(t):
        return
    base = dict(_base(t))
    prefs = trip_preferences(t)
    for k, v in changed.items():
        if k not in PREF_KEYS:
            continue
        if k in prefs:
            base[k] = prefs[k]
        else:
            base.pop(k, None)  # e.g. departure_time='any' clears it
    _save(conn, t, base, travellers(t))


# ------------------------------------------------------------------ split
def _split_paise(total: float, weights: list[float]) -> list[float]:
    """Split total by weights in whole paise; leftover paise go to the largest remainders, so the
    shares always add up exactly to total."""
    paise = round(total * 100)
    s = sum(weights)
    raw = [paise * w / s for w in weights]
    base = [int(r) for r in raw]
    left = paise - sum(base)
    for i in sorted(range(len(raw)), key=lambda i: (-(raw[i] - base[i]), i))[:left]:
        base[i] += 1
    return [b / 100 for b in base]


def split_costs(conn, trip_id: str, travellers_: list[str] | None = None,
                shares: dict[str, float] | None = None) -> dict:
    t = get_trip(conn, trip_id)
    group = travellers(t)
    if travellers_:
        if isinstance(travellers_, str):
            travellers_ = [x.strip() for x in travellers_.replace(" and ", ",").split(",")]
        names = []
        for x in travellers_:
            n = _name(x)
            if n.lower() in (m.lower() for m in names):
                raise IfGoError(f"{n} is listed twice.")
            names.append(n)
    else:
        names = [g["name"] for g in group]
    if not names:
        raise IfGoError("Nobody to split between. Add travellers with add_traveller, or pass their names "
                        "in travellers, e.g. ['Asha', 'Ben'].")
    if len(names) > MAX_TRAVELLERS:
        raise IfGoError(f"At most {MAX_TRAVELLERS} people can share a trip.")
    stored = {g["name"].lower(): g.get("share", 1) for g in group}
    if shares is not None and not isinstance(shares, dict):
        raise IfGoError('shares must map names to weights, e.g. {"Asha": 2, "Ben": 1}.')
    given = {_name(k).lower(): _weight(v, k) for k, v in (shares or {}).items()}
    unknown = [_name(k) for k in (shares or {}) if _name(k).lower() not in (n.lower() for n in names)]
    if unknown:
        raise IfGoError(f"shares names someone who is not in the split: {', '.join(unknown)}. "
                        f"People in the split: {_names(names)}.")
    weights = [given.get(n.lower(), stored.get(n.lower(), 1)) for n in names]

    def total(kind: str) -> float:
        return engine._money(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE trip_id=? "
                                          "AND entry_type=?", (t["id"], kind)).fetchone()[0])
    charges, refunds, fees = total("charge"), -total("refund"), total("fee")
    net = engine._trip_net(conn, t["id"])
    amounts = _split_paise(max(net, 0.0), weights)
    even = len(set(weights)) == 1
    people = [{"name": n, "share": w, "amount": a} for n, w, a in zip(names, weights, amounts)]
    adds_up = abs(sum(amounts) - max(net, 0.0)) < 0.005
    if net <= 0:
        headline = f"Nothing to split yet: {t['title']} has no money spent."
    elif even:
        lo, hi = min(amounts), max(amounts)
        each = _inr(lo) if lo == hi else f"{_inr(lo)} to {_inr(hi)} (paise rounding)"
        headline = f"{_inr(net)} split evenly between {len(names)}: {each} each."
    else:
        headline = (f"{_inr(net)} split by shares: "
                    + "; ".join(f"{p['name']} {_inr(p['amount'])}" for p in people) + ".")
    pending = [a["token"] for a in rows(conn.execute(
        "SELECT token, payload FROM authorizations WHERE status='pending'")) if json.loads(a["payload"]).get("trip_id") == t["id"]]
    if pending:
        headline += f" {len(pending)} action(s) still wait for approval and are not included."
    return {"trip_id": t["id"], "headline": headline, "method": "even" if even else "weighted",
            "people": people, "net_spent": net,
            "equation": (f"{_inr(charges)} charges − {_inr(refunds)} refunds + {_inr(fees)} fees = {_inr(net)}; "
                         f"shares add up to {_inr(sum(amounts))}"),
            "adds_up": adds_up}


def group_section(conn, trip: dict) -> dict | None:
    """Travellers and the current split, for the trip summary. None on a solo trip."""
    group = travellers(trip)
    if not group:
        return None
    s = split_costs(conn, trip["id"])
    return {"travellers": [{"name": g["name"], "email": g.get("email"), "share": g.get("share", 1)} for g in group],
            "split": {k: s[k] for k in ("headline", "method", "people", "adds_up")}}


# ------------------------------------------------------------------ email
def _smtp_config() -> dict | None:
    host = os.environ.get("IFGO_SMTP_HOST", "").strip()
    if not host:
        return None
    user = os.environ.get("IFGO_SMTP_USER", "").strip()
    return {"host": host, "port": int(os.environ.get("IFGO_SMTP_PORT", "587") or 587), "user": user,
            "password": os.environ.get("IFGO_SMTP_PASSWORD", ""),
            "sender": os.environ.get("IFGO_SMTP_FROM", "").strip() or user}


def compose(conn, trip_id: str) -> tuple[str, str]:
    s = engine.trip_summary(conn, trip_id)
    t = get_trip(conn, trip_id)
    lines = [f"IF/GO trip confirmation: {s['title']}", "", s["headline"], "", "ITINERARY"]
    for day in s["itinerary"]:
        if day["items"]:
            lines.append(day["day"])
            for i in day["items"]:
                lines.append(f"  {i['time'] or '--:--'}  {i['what']}  [{i['booking_id']}]")
    if s["missing"]:
        lines += ["", "STILL TO BOOK"] + [f"  {m}" for m in s["missing"]]
    m = s["money"]
    lines += ["", "MONEY", f"  {m['equation']}", f"  Trip budget {_inr(m['trip_budget'])}; "
              + (f"{_inr(m['remaining'])} left." if m["remaining"] >= 0 else f"{_inr(-m['remaining'])} over budget.")]
    g = group_section(conn, t)
    if g:
        lines += ["", "WHO PAYS WHAT", f"  {g['split']['headline']}"]
        lines += [f"  {p['name']}: {_inr(p['amount'])}" for p in g["split"]["people"]]
    lines += ["", "IF/GO books against a simulated travel market: no real tickets were issued.",
              "Sent by IF/GO, the voice-first travel agent."]
    subject = f"IF/GO confirmation: {s['title']} ({engine._date_range(t['start_date'], t['end_date'])})"
    return subject, "\n".join(lines)


def email_confirmation(conn, trip_id: str, to: list[str] | str | None = None) -> dict:
    t = get_trip(conn, trip_id)
    if isinstance(to, str):
        to = [x for x in re.split(r"[,;\s]+", to) if x]
    if to:
        recipients = [_email(a) for a in to]
    else:
        recipients = [g["email"] for g in travellers(t) if g.get("email")]
        if not recipients:
            raise IfGoError("No email addresses to send to. Give them in to, or add travellers with an email "
                            "using add_traveller.")
    recipients = list(dict.fromkeys(a.lower() for a in recipients))
    if len(recipients) > MAX_RECIPIENTS:
        raise IfGoError(f"At most {MAX_RECIPIENTS} recipients per email.")
    subject, body = compose(conn, t["id"])
    cfg = _smtp_config()
    status, detail = "simulated", "No mail server is configured, so the email was saved in the outbox, not delivered."
    if cfg:
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, cfg["sender"], ", ".join(recipients)
        msg.set_content(body)
        try:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=8) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                if cfg["user"]:
                    smtp.login(cfg["user"], cfg["password"])
                smtp.send_message(msg)
            status, detail = "sent", f"Delivered to the mail server for {len(recipients)} recipient(s)."
        except (OSError, smtplib.SMTPException) as e:
            status, detail = "failed", f"The mail server refused or did not answer ({type(e).__name__}). Nothing was sent."
    with _tx(conn):
        cur = conn.execute("INSERT INTO outbox (trip_id, recipients, subject, body, status, detail) "
                           "VALUES (?,?,?,?,?,?)", (t["id"], json.dumps(recipients), subject, body, status, detail))
        email_id = cur.lastrowid
    saved = row(conn.execute("SELECT id, status FROM outbox WHERE id=?", (email_id,)))  # read back
    who = _names(recipients)
    headline = {"sent": f"Confirmation emailed to {who}.",
                "simulated": f"Confirmation for {who} is ready in the outbox (email delivery is simulated here).",
                "failed": f"Could not email {who}: {detail}"}[status]
    out = {"email_id": saved["id"], "status": saved["status"], "headline": headline, "recipients": recipients,
           "subject": subject, "detail": detail, "preview": body[:600]}
    if status == "failed":
        out["error"] = headline
    return out


def list_emails(conn, trip_id: str | None = None) -> list[dict]:
    if trip_id:
        trip_id = get_trip(conn, trip_id)["id"]
    q = "SELECT id, ts, trip_id, recipients, subject, status, detail FROM outbox"
    out = rows(conn.execute(q + (" WHERE trip_id=?" if trip_id else "") + " ORDER BY id DESC LIMIT 20",
                            (trip_id,) if trip_id else ()))
    for o in out:
        o["recipients"] = json.loads(o["recipients"])
    return out
