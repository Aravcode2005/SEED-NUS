"""Error-handling fuzzer for IF/GO over real MCP Streamable HTTP (public Host header).

For every tool the server lists, sends bad inputs (unknown ids, impossible
dates, negative money, empty strings, wrong legs, missing required args, wrong
types) and checks each answer is a plain error the judge's AI can read out:

  FAIL  stack trace / "Traceback" / "Internal Server Error" in the answer
  FAIL  no answer within 2 s, or the connection broke
  FAIL  opaque error ("Error executing tool X" with no reason)
  FAIL  clearly invalid input accepted (unknown id, bad date, end before start, ...)
  WARN  questionable input accepted (priority 99, top=-1, ...), pydantic noise,
        protocol-level error instead of a tool error, tracebacks in the server log

Then checks the server is still healthy (get_status, reconcile balanced), and
the IFGO_ALLOWED_HOSTS behaviour on /mcp and /api with raw HTTP.

    python scripts/fuzz_errors.py            # exit code 0 only if there are no FAILs
    python scripts/fuzz_errors.py --verbose  # print every case, not only problems
"""
from __future__ import annotations

import asyncio
import re
import sys
from dataclasses import dataclass

import httpx2

from _live import (B, DIM, G, PUBLIC_HOST, R, X, Y, HarnessError, LiveServer, Outcome, call, crash_marker, find,
                   client_host, diagnose, flatten_exc, leaf, mcp_client, short)

VERBOSE = "--verbose" in sys.argv
HANG_S = 2.0
PYD = "error is raw pydantic text: "
HARD, SOFT, ANY = "error", "reject", "any"   # expectations: must error / should error / just don't crash

BAD_DATES = ["tomorrow", "2026-13-40", ""]
DATE_PARAMS = {"date", "start_date", "end_date", "check_in", "check_out", "on_date"}


@dataclass
class Case:
    tool: str
    args: dict
    expect: str
    why: str


class Ctx:
    """Valid ids created up front, so each case breaks exactly one thing."""
    trip_id = "T-NOPE-SETUP"
    booking_id = "BK-NOPE-SETUP"
    item = "NOPE-ITEM-SETUP"          # booked outbound item
    item2 = "NOPE-ITEM2-SETUP"        # another outbound option
    activity = "NOPE-ACT-SETUP"
    approved_token = None
    token_param = "token"
    notes: list[str] = []


def base_value(name: str, ctx: Ctx, schema: dict | None = None):
    table = {
        "trip_id": ctx.trip_id, "booking_id": ctx.booking_id, "token": "tok-does-not-exist",
        "origin": "Mumbai", "destination": "Goa", "city": "Goa",
        "date": "2026-12-20", "on_date": "2026-12-20", "start_date": "2026-12-20", "end_date": "2026-12-23",
        "check_in": "2026-12-20", "check_out": "2026-12-23",
        "budget_cap": 40000, "priority": 3, "title": "Fuzz trip", "leg": "outbound", "top": 3,
        "item_ids": [ctx.item2], "inventory_ids": [ctx.item2], "new_item_id": ctx.item2,
        "new_inventory_id": ctx.item2, "scenario": "empty", "event_key": "fuzz_event", "status": "pending",
        "likelihood": 0.5, "amount": 50000, "interests": ["beach"], "departure_time": "morning",
        "transport": "any", "min_rating": 3, "min_hotel_rating": 3, "max_hotel_per_night": 5000,
        "refundable_only": False, "include_trains": False, "interest": "beach", "kind": "flight",
        "package": "recommended", "needs_hotel": True, "notes": "",
        "authorization_token": "tok-does-not-exist",
    }
    if name in table:
        return table[name]
    t = _type(schema or {})
    return {"string": "fuzz", "number": 1, "integer": 1, "boolean": False, "array": []}.get(t)


def _type(schema: dict):
    return schema.get("type") or next((a.get("type") for a in schema.get("anyOf", []) if a.get("type") != "null"),
                                      None)


def bad_values(name: str, schema: dict) -> list[tuple[object, str, str]]:
    """(value, expectation, description) for one parameter."""
    t = _type(schema)
    if name == "trip_id":
        return [("T-NOPE", HARD, "unknown trip"), ("", HARD, "empty trip id")]
    if name == "booking_id":
        return [("BK-NOPE", HARD, "unknown booking"), ("", HARD, "empty booking id")]
    if name in ("token", "authorization_token"):
        return [("tok-nope", HARD, "unknown token"), ("", HARD, "empty token")]
    if name in ("item_ids", "inventory_ids"):
        return [(["NOPE-1"], HARD, "unknown item"), ([], HARD, "empty item list"),
                ("NOPE-1", SOFT, "string instead of list")]
    if name in ("new_item_id", "new_inventory_id"):
        return [("NOPE-1", HARD, "unknown item"), ("", HARD, "empty item id")]
    if name in DATE_PARAMS:
        return [(d, HARD, f"bad date {d!r}") for d in BAD_DATES]
    if name == "leg":
        return [("sideways", HARD, "unknown leg"), ("", HARD, "empty leg"), ("Outbound ", SOFT, "leg with case/space")]
    if name == "scenario":
        return [("bogus", HARD, "unknown scenario")]
    if name in ("origin", "destination", "city"):
        return [("", HARD, f"empty {name}"), ("   ", SOFT, f"blank {name}")]
    if name in ("budget_cap", "amount"):
        return [(-100, HARD, f"negative {name}"), ("abc", HARD, f"non-numeric {name}")]
    if name == "priority":
        return [(99, SOFT, "priority out of 1..5"), ("high", HARD, "non-numeric priority")]
    if name == "likelihood":
        return [(5, SOFT, "likelihood > 1"), (-1, SOFT, "likelihood < 0")]
    if name == "event_key":
        return [("no_such_event", ANY, "unknown event (documented: creates it)"), ("", HARD, "empty event key")]
    if name == "status":
        return [("maybe", HARD, "unknown status")]
    if name == "top":
        return [(-1, SOFT, "negative top"), (0, SOFT, "top 0"), ("three", HARD, "non-numeric top")]
    if name in ("min_rating", "min_hotel_rating"):
        return [(-1, SOFT, f"negative {name}"), (11, SOFT, f"{name} above 5"), ("good", HARD, f"non-numeric {name}")]
    if name == "max_hotel_per_night":
        return [(-5, SOFT, "negative max per night")]
    if name == "departure_time":
        return [("midnight", SOFT, "unknown time of day")]
    if name == "transport":
        return [("rocket", SOFT, "unknown transport")]
    if name == "kind":
        return [("spaceship", SOFT, "unknown kind")]
    if name == "package":
        return [("bogus", SOFT, "unknown package")]
    if name == "title":
        return [("", SOFT, "empty title")]
    if name == "interests":
        return [("beach", ANY, "string instead of list"), ([], ANY, "empty list")]
    # generic fallbacks by JSON type
    if t == "string":
        return [("", ANY, f"empty {name}")]
    if t in ("number", "integer"):
        return [("abc", HARD, f"non-numeric {name}"), (-1, ANY, f"negative {name}")]
    if t == "boolean":
        return [("notabool", ANY, f"non-boolean {name}")]
    if t == "array":
        return [("x", ANY, f"non-list {name}")]
    return [(None, ANY, f"null {name}")]


def build_cases(tools, ctx: Ctx) -> list[Case]:
    cases: list[Case] = []
    for t in tools:
        schema = t.input_schema or {}
        props: dict = schema.get("properties") or {}
        required: list[str] = list(schema.get("required") or [])
        base = {p: base_value(p, ctx, props.get(p)) for p in required}
        unknown_required = [p for p in required if base[p] is None]
        if unknown_required:
            ctx.notes.append(f"{t.name}: no valid sample value for {unknown_required}; mutating anyway")
        if required:
            cases.append(Case(t.name, {}, HARD, "all required args missing"))
            if len(required) > 1:
                for p in required:
                    cases.append(Case(t.name, {k: v for k, v in base.items() if k != p}, HARD, f"missing {p}"))
        for p, ps in props.items():
            for value, expect, why in bad_values(p, ps):
                if p not in required and expect == HARD and isinstance(value, str) and not value.strip():
                    expect = SOFT  # empty optional filter may legitimately mean "no filter"
                args = dict(base)
                args[p] = value
                cases.append(Case(t.name, args, expect, why))
    names = {t.name for t in tools}

    def add(tool, args, expect, why):
        if tool in names:
            cases.append(Case(tool, args, expect, why))

    trip = dict(title="Fuzz", origin="Mumbai", destination="Goa", start_date="2026-12-20",
                end_date="2026-12-23", budget_cap=40000)
    add("create_trip", {**trip, "start_date": "2026-12-23", "end_date": "2026-12-20"}, HARD, "end before start")
    add("create_trip", {**trip, "budget_cap": -100}, HARD, "negative budget")
    add("create_trip", {**trip, "budget_cap": 0}, SOFT, "zero budget")
    add("create_trip", {**trip, "origin": "Goa"}, SOFT, "origin == destination")
    add("update_trip", {"trip_id": ctx.trip_id, "end_date": "2026-12-10"}, HARD, "new end before start")
    add("update_trip", {"trip_id": ctx.trip_id, "start_date": "2026-12-30"}, HARD, "new start after end")
    add("update_trip", {"trip_id": ctx.trip_id, "budget_cap": -5}, HARD, "negative budget_cap")
    add("update_trip", {"trip_id": ctx.trip_id}, SOFT, "no fields to change")
    add("search_stays", {"city": "Goa", "check_in": "2026-12-23", "check_out": "2026-12-20"}, HARD,
        "check_out before check_in")
    add("search_stays", {"city": "Goa", "check_in": "2026-12-20", "check_out": "2026-12-20"}, SOFT,
        "zero-night stay")
    add("search_flights", {"origin": "Goa", "destination": "Goa", "date": "2026-12-20"}, SOFT,
        "origin == destination")
    add("cancel_booking", {}, HARD, "neither booking_id nor trip_id")
    add("request_cancellation", {}, HARD, "neither booking_id nor trip_id")
    add("change_booking", {"booking_id": ctx.booking_id, "new_item_id": ctx.activity}, HARD,
        "change a flight booking into an activity")
    add("change_booking", {"booking_id": ctx.booking_id, "new_item_id": ctx.item}, HARD,
        "change a booking to the item it already has")
    add("set_total_budget", {"amount": 0}, SOFT, "zero total budget")
    # reset last: it wipes the setup ids
    cases.sort(key=lambda c: c.tool == "reset_demo_data")
    return cases


async def setup(client, names: set[str], ctx: Ctx) -> Ctx:

    async def must(tool, **args):
        o = await call(client, tool, args, timeout=10)
        if o.error_message is not None:
            raise HarnessError(f"setup call {tool}({short(args)}) failed: {short(o.error_message, 300)}")
        return o.data

    if "reset_demo_data" in names:
        await must("reset_demo_data", scenario="empty")
    trip = await must("create_trip", title="Fuzz setup", origin="Mumbai", destination="Goa",
                      start_date="2026-12-20", end_date="2026-12-23", budget_cap=40000)
    ctx.trip_id = find(trip, "trip_id", "id") or ctx.trip_id
    if "search_flights" in names:
        fl = await must("search_flights", origin="Mumbai", destination="Goa", date="2026-12-20")
        fl = fl if isinstance(fl, list) else (find(fl, "options", "results", "flights") or [])
        if len(fl) >= 2:
            ctx.item, ctx.item2 = fl[0]["id"], fl[1]["id"]
    if "search_activities" in names:
        acts = await must("search_activities", city="Goa", date="2026-12-21")
        acts = acts if isinstance(acts, list) else (find(acts, "options", "results", "activities") or [])
        if acts:
            ctx.activity = acts[0]["id"]
    if "book_item" in names and not ctx.item.startswith("NOPE"):
        req = await must("book_item", trip_id=ctx.trip_id, item_ids=[ctx.item])
        tok = find(req, "authorization_token", "token")
        res = await must("approve_action", **{ctx.token_param: tok})
        ctx.approved_token = tok
        for b in res.get("bookings") or []:
            if b.get("inventory_id") == ctx.item:
                ctx.booking_id = b["id"]
    return ctx


def assess(c: Case, o: Outcome) -> tuple[str, str]:
    """('ok'|'warn'|'fail', message)."""
    err = o.error_message
    if o.timed_out:
        return "fail", f"hung: {o.exc}"
    if o.elapsed > HANG_S:
        return "fail", f"slow: {o.elapsed:.2f}s (> {HANG_S:.0f}s)"
    m = crash_marker(o.text) or crash_marker(o.blob) or (crash_marker(o.exc) if o.exc else None)
    if m:
        return "fail", f"crash text {m!r} in answer: {short(o.exc or o.text, 300)}"
    if o.exc:
        low = o.exc.lower()
        if any(k in low for k in ("connect", "closed", "remote", "broken", "reset", "eof")):
            return "fail", f"connection problem: {short(o.exc, 300)}"
        return "warn", f"protocol-level error instead of a tool error: {short(o.exc, 300)}"
    if err is not None:
        if re.fullmatch(r"\s*Error executing tool \w+\s*", err):
            return "fail", f"opaque error with no reason: {err!r}"
        if "validation error for" in err or "pydantic" in err:
            return "warn", f"{PYD}{short(err, 200)}"
        if not err.strip():
            return "fail", "empty error message"
        return "ok", short(err, 200)
    if c.expect == HARD:
        return "fail", f"accepted invalid input ({c.why}); returned {short(o.blob, 200)}"
    if c.expect == SOFT:
        return "warn", f"accepted questionable input ({c.why}); returned {short(o.blob, 160)}"
    return "ok", f"accepted: {short(o.blob, 120)}"


async def stateful_checks(client, ctx: Ctx, names: set[str]) -> list[tuple[str, str, str]]:
    """Double-booking and double-approval must be plain errors with nothing charged."""
    out = []
    if ctx.approved_token and "approve_action" in names:
        o = await call(client, "approve_action", {ctx.token_param: ctx.approved_token}, timeout=HANG_S + 1)
        lvl, msg = assess(Case("approve_action", {}, HARD, "approve the same token twice"), o)
        out.append((lvl, "approve_action(same token twice)", msg))
    if "book_item" in names and not ctx.booking_id.startswith("BK-NOPE"):
        o = await call(client, "book_item", {"trip_id": ctx.trip_id, "item_ids": [ctx.item]}, timeout=HANG_S + 1)
        if o.error_message is None:
            tok = find(o.data, "authorization_token", "token")
            o = await call(client, "approve_action", {ctx.token_param: tok}, timeout=HANG_S + 1)
        lvl, msg = assess(Case("book_item", {}, HARD, "book the same flight again"), o)
        if lvl == "ok" and "already booked" not in (o.error_message or ""):
            lvl, msg = "warn", f"error does not say 'already booked': {msg}"
        out.append((lvl, "book_item(same item twice)+approve", msg))
        o2 = await call(client, "book_item", {"trip_id": ctx.trip_id, "item_ids": [ctx.item2]}, timeout=HANG_S + 1)
        if o2.error_message is None:
            tok = find(o2.data, "authorization_token", "token")
            o2 = await call(client, "approve_action", {ctx.token_param: tok}, timeout=HANG_S + 1)
        lvl, msg = assess(Case("book_item", {}, HARD, "second outbound flight"), o2)
        if lvl == "ok" and "already booked" not in (o2.error_message or ""):
            lvl, msg = "warn", f"error does not say 'already booked': {msg}"
        out.append((lvl, "book_item(second outbound)+approve", msg))
    return out


# ------------------------------------------------------------------ host checks
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "ifgo-fuzz", "version": "0"}}}
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


async def probe(server: LiveServer, host: str) -> tuple[int, int, str]:
    async with httpx2.AsyncClient(timeout=5) as h:
        m = await h.post(f"{server.base}/mcp", json=INIT, headers={**MCP_HEADERS, "Host": host})
        a = await h.get(f"{server.base}/api/status", headers={"Host": host})
    return m.status_code, a.status_code, short(m.text, 120)


async def host_checks() -> list[tuple[str, str, str]]:
    out = []

    def expect(label, got, ok):
        out.append(("ok" if ok else "fail", label, f"HTTP {got}"))

    refused = (403, 421)
    try:
        with LiveServer(allowed_hosts=None) as s:
            m, a, _ = await probe(s, PUBLIC_HOST)
            expect(f"unset, Host {PUBLIC_HOST}: /mcp refused (421)", m, m in refused)
            expect(f"unset, Host {PUBLIC_HOST}: /api refused (403)", a, a in refused)
            m, a, body = await probe(s, f"127.0.0.1:{s.port}")
            expect("unset, Host 127.0.0.1: /mcp 200", f"{m} {body if m != 200 else ''}", m == 200)
            expect("unset, Host 127.0.0.1: /api 200", a, a == 200)
        with LiveServer(allowed_hosts=PUBLIC_HOST) as s:
            m, a, body = await probe(s, PUBLIC_HOST)
            expect(f"set={PUBLIC_HOST}, Host {PUBLIC_HOST}: /mcp 200", f"{m} {body if m != 200 else ''}", m == 200)
            expect(f"set={PUBLIC_HOST}, Host {PUBLIC_HOST}: /api 200", a, a == 200)
            m, a, _ = await probe(s, "evil.example.net")
            expect(f"set={PUBLIC_HOST}, Host evil.example.net: /mcp refused", m, m in refused)
            expect(f"set={PUBLIC_HOST}, Host evil.example.net: /api refused", a, a in refused)
        with LiveServer(allowed_hosts="*") as s:
            m, a, body = await probe(s, PUBLIC_HOST)
            expect(f"set=*, Host {PUBLIC_HOST}: /mcp 200", f"{m} {body if m != 200 else ''}", m == 200)
            expect(f"set=*, Host {PUBLIC_HOST}: /api 200", a, a == 200)
    except HarnessError as e:
        out.append(("fail", "host checks: server start", str(e)[:400]))
    except Exception as e:
        out.append(("fail", "host checks", flatten_exc(e)))
    return out


# ------------------------------------------------------------------------ main
async def amain() -> int:
    print(f"{B}IF/GO error fuzzer{X}  (Streamable HTTP, Host: {PUBLIC_HOST})")
    results: list[tuple[str, str, str]] = []   # (level, label, message)
    try:
        server = LiveServer(allowed_hosts=PUBLIC_HOST, scenario="empty").start()
    except HarnessError as e:
        print(f"{R}HARNESS: {e}{X}")
        return 2
    for n in server.notes:
        print(f"{Y}NOTE{X} {n}")
    print(f"{DIM}server {server.base}, Host header {client_host(server)}{X}")
    code = 0
    log = ""
    try:
        async with mcp_client(server, client_host(server)) as client:
            tools = (await client.list_tools()).tools
            names = {t.name for t in tools}
            print(f"{len(tools)} tools: {', '.join(sorted(names))}")
            ctx = Ctx()
            ctx.notes = []
            appr = next((t for t in tools if t.name == "approve_action"), None)
            if appr:
                req = (appr.input_schema or {}).get("required") or ["token"]
                ctx.token_param = req[0]
            try:
                await setup(client, names, ctx)
            except HarnessError as e:
                results.append(("fail", "setup (valid calls before fuzzing)", str(e)))
                print(f"{R}FAIL{X} setup: {e}\n     continuing with whatever ids setup got")
            print(f"{DIM}setup: trip {ctx.trip_id}, booking {ctx.booking_id}, items {ctx.item}, {ctx.item2}, "
                  f"activity {ctx.activity}{X}")
            for n in ctx.notes:
                print(f"{Y}NOTE{X} {n}")
            for lvl, label, msg in await stateful_checks(client, ctx, names):  # before any reset case
                results.append((lvl, label, msg))
                col = {"ok": G, "warn": Y, "fail": R}[lvl]
                print(f"{col}{lvl.upper():4}{X} {label}\n           {DIM}{msg}{X}")
            cases = build_cases(tools, ctx)
            print(f"{len(cases)} cases\n")
            for c in cases:
                o = await call(client, c.tool, c.args, timeout=HANG_S + 1)
                lvl, msg = assess(c, o)
                label = f"{c.tool}({short(c.args, 90)}) [{c.why}]"
                results.append((lvl, label, msg))
                if (lvl != "ok" and not msg.startswith(PYD)) or VERBOSE:
                    col = {"ok": G, "warn": Y, "fail": R}[lvl]
                    print(f"{col}{lvl.upper():4}{X} {o.elapsed * 1000:5.0f} ms  {label}\n           {DIM}{msg}{X}")
                if o.timed_out or not server.alive():
                    print(f"{R}server hung or died; stopping fuzz{X}")
                    break

            # health afterwards
            st = await call(client, "get_status", {}, timeout=HANG_S + 1)
            ok = st.error_message is None and st.elapsed < HANG_S
            results.append(("ok" if ok else "fail", "health: get_status after fuzz",
                            f"{st.elapsed * 1000:.0f} ms" if ok else short(st.error_message, 200)))
            if "reconcile" in names:
                rc = await call(client, "reconcile", {}, timeout=HANG_S + 1)
                bal = isinstance(rc.data, dict) and rc.data.get("balanced") is True
                results.append(("ok" if bal else "fail", "health: reconcile balanced after fuzz",
                                short(rc.blob, 160)))
    except BaseException as e:
        if isinstance(e, KeyboardInterrupt):
            raise
        if (inner := leaf(e, HarnessError)) is not None:
            print(f"{R}HARNESS: {inner}{X}")
            code = 2
        else:
            print(f"{R}CONNECTION/PROTOCOL FAILURE: {flatten_exc(e)}{X}\n  {diagnose(server, client_host(server))}")
            code = 1
    finally:
        alive = server.alive()
        log = server.log()
        server.cleanup()
    results.append(("ok" if alive else "fail", "health: server process alive after fuzz", ""))
    if (n := log.count("Traceback")):
        tools_hit = sorted(set(re.findall(r"Error executing tool (\w+)", log)))
        results.append(("warn", f"server log has {n} traceback(s)",
                        f"tools: {', '.join(tools_hit) or '?'}; last: "
                        + short(log[log.rfind("Traceback"):].splitlines()[-1] if log else "", 200)))

    print(f"\n{B}Host checks (IFGO_ALLOWED_HOSTS){X}")
    hc = await host_checks()
    for lvl, label, msg in hc:
        col = {"ok": G, "warn": Y, "fail": R}[lvl]
        print(f"{col}{lvl.upper():4}{X} {label}: {msg}")
    results += hc

    fails = [r for r in results if r[0] == "fail"]
    warns = [r for r in results if r[0] == "warn"]
    print(f"\n{B}Result:{X} {len(results)} checks, {len(fails)} FAIL, {len(warns)} WARN")
    pyd = [r for r in warns if r[2].startswith(PYD)]
    if pyd:
        tools_p = sorted({r[1].split("(", 1)[0] for r in pyd})
        warns = [r for r in warns if not r[2].startswith(PYD)] + [(
            "warn", f"{len(pyd)} cases answered with raw pydantic validation text",
            f"tools: {', '.join(tools_p)}; e.g. {pyd[0][2][len(PYD):][:160]}")]
    for lvl, label, msg in fails + warns:
        col = R if lvl == "fail" else Y
        print(f"  {col}{lvl.upper()}{X} {label}: {msg}")
    if fails and code == 0:
        code = 1
    print(f"{G + B}PASS{X}" if code == 0 else f"{R + B}FAIL (exit {code}){X}")
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(amain()))
