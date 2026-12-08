"""Judge rehearsal for IF/GO over real MCP Streamable HTTP with a public Host header.

Plays the finale from the hackathon guideline (plan Mumbai -> Goa, book, change
twice, cancel, check the money) against a fresh `python -m ifgo.web` subprocess,
using only MCP tool calls, and asserts the pass condition:

  * every call answers in under 1 second
  * no tool result is an error (or mentions "error")
  * get_trip_summary: charges - refunds + fees == net_spent (within 0.01),
    within_budget is true and reconciled.balanced is true

    python scripts/rehearsal.py            # exit code 0 only on a full pass
    python scripts/rehearsal.py --verbose  # also dump full JSON results
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

from _live import (B, C, DIM, G, PUBLIC_HOST, R, X, Y, HarnessError, LiveServer, call, crash_marker, find,
                   client_host, diagnose, flatten_exc, leaf, mcp_client, short)

VERBOSE = "--verbose" in sys.argv
CALL_LIMIT_S = 1.0
TRIP = dict(title="Goa beach trip", origin="Mumbai", destination="Goa",
            start_date="2026-12-20", end_date="2026-12-23", budget_cap=40000)
NEEDED = {"reset_demo_data", "create_trip", "set_preferences", "compare_options", "book_item", "approve_action",
          "change_booking", "update_trip", "cancel_booking", "get_trip_summary", "search_stays"}


ALIASES = {"token": ["authorization_token"], "authorization_token": ["token"],
           "item_ids": ["inventory_ids"], "inventory_ids": ["item_ids"],
           "new_item_id": ["new_inventory_id"], "new_inventory_id": ["new_item_id"]}


class StepFailed(Exception):
    pass


class Rehearsal:
    def __init__(self, client):
        self.c = client
        self.failures: list[str] = []
        self.warnings: list[str] = []
        self.calls = 0
        self.slowest = (0.0, "")
        self.t0 = time.perf_counter()
        self.props: dict[str, set[str]] = {}
        self.noted: set[str] = set()

    def remap(self, name: str, args: dict) -> dict:
        """Use the server's real parameter names when they differ from the contract's wording."""
        props = self.props.get(name)
        if not props:
            return args
        out = {}
        for k, v in args.items():
            if k not in props:
                alt = next((a for a in ALIASES.get(k, []) if a in props), None)
                if alt:
                    note = f"{name} takes {alt!r} (not {k!r})"
                    if note not in self.noted:
                        self.noted.add(note)
                        print(f"   {DIM}note: {note}{X}")
                    k = alt
            out[k] = v
        return out

    # -------------------------------------------------------------- plumbing
    def judge(self, text: str) -> None:
        print(f"\n{B}{C}Judge:{X} {text}")

    def fail(self, msg: str) -> None:
        self.failures.append(msg)
        print(f"   {R}FAIL{X} {msg}")

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)
        print(f"   {Y}WARN{X} {msg}")

    async def tool(self, name: str, critical: bool = True, **args):
        args = self.remap(name, args)
        o = await call(self.c, name, args, timeout=10.0)
        self.calls += 1
        if o.elapsed > self.slowest[0]:
            self.slowest = (o.elapsed, name)
        t = f"{(time.perf_counter() - self.t0):6.2f}s"
        ms = f"{o.elapsed * 1000:6.0f} ms"
        col = G if o.elapsed < CALL_LIMIT_S else R
        print(f"{DIM}{t}{X} {col}{ms}{X}  {name}({short(args, 110)})")
        problem = None
        if o.elapsed >= CALL_LIMIT_S:
            self.fail(f"{name} took {o.elapsed:.2f}s (limit {CALL_LIMIT_S:.0f}s)")
        if o.error_message is not None:
            problem = f"{name} returned an error: {short(o.error_message, 300)}"
        elif (m := crash_marker(o.blob)):
            problem = f"{name} result contains {m!r}: {short(o.blob, 300)}"
        elif "error" in o.blob.lower():
            problem = f"{name} result mentions 'error': {short(o.blob, 300)}"
        if VERBOSE:
            print(DIM + json.dumps(o.data, indent=2, default=str)[:4000] + X)
        if problem:
            self.fail(problem)
            if critical:
                raise StepFailed(problem)
        return o.data

    def say(self, text: str) -> None:
        print(f"   {G}IF/GO:{X} {text}")

    async def book_and_approve(self, trip_id: str, item_ids: list[str], label: str) -> dict:
        req = await self.tool("book_item", trip_id=trip_id, item_ids=item_ids)
        token = find(req, "authorization_token", "token")
        if not token:
            raise StepFailed(f"book_item for {label} returned no authorization_token: {short(req, 300)}")
        summary = find(req, 'summary') or ''
        self.say(f"{label}: {short(summary, 200)} (amount {find(req, 'amount')})")
        if "NOTE:" in summary or "WARNING:" in summary:
            self.warn(f"{label}: the quote carries a caution the judge would hear: {short(summary, 300)}")
        return await self.approve(token, label)

    async def approve(self, token: str, label: str) -> dict:
        self.judge("Yes, go ahead.")
        res = await self.tool("approve_action", token=token)
        if res.get("result") != "SUCCESS":
            raise StepFailed(f"approve_action for {label} did not return SUCCESS: {short(res, 300)}")
        self.say(f"{label}: SUCCESS")
        return res

    @staticmethod
    def booking_for(approve_result: dict, inventory_id: str) -> str:
        for b in approve_result.get("bookings") or []:
            if b.get("inventory_id") == inventory_id and b.get("status") == "confirmed":
                return b["id"]
        raise StepFailed(f"approve_action result has no confirmed booking for {inventory_id}: "
                         f"{short(approve_result.get('bookings'), 300)}")

    @staticmethod
    def option_ids(cmp: dict) -> list[str]:
        return [o["id"] for o in (cmp.get("options") or []) if o.get("id")]

    # ---------------------------------------------------------------- script
    async def run(self) -> None:
        listed = (await self.c.list_tools()).tools
        tools = {t.name for t in listed}
        self.props = {t.name: set(((t.input_schema or {}).get("properties") or {}).keys()) for t in listed}
        missing = sorted(NEEDED - tools)
        if missing:
            raise HarnessError(f"server does not expose required tools: {', '.join(missing)} "
                               f"(has {len(tools)} tools)")

        print(f"\n{B}1. Fresh start{X}")
        await self.tool("reset_demo_data", scenario="empty")

        print(f"\n{B}2. Plan the trip{X}")
        self.judge("Plan a trip from Mumbai to Goa, 20 to 23 December, budget 40,000. "
                   "I like beaches and morning flights.")
        trip = await self.tool("create_trip", **TRIP)
        trip_id = find(trip, "trip_id", "id")
        if not trip_id:
            raise StepFailed(f"create_trip returned no trip id: {short(trip, 300)}")
        self.say(f"Created {trip_id} (verdict {find(trip, 'verdict')})")
        prefs = await self.tool("set_preferences", trip_id=trip_id, interests=["beach"], departure_time="morning")
        if find(prefs, "preferences") is None:
            self.warn(f"set_preferences result has no 'preferences': {short(prefs)}")

        print(f"\n{B}3. Compare and book{X}")
        picks: dict[str, list[str]] = {}
        for leg in ("outbound", "return", "stay", "activities"):
            cmp = await self.tool("compare_options", trip_id=trip_id, leg=leg, top=3)
            ids = self.option_ids(cmp)
            if not ids:
                raise StepFailed(f"compare_options({leg}) returned no options: {short(cmp, 300)}")
            for o in cmp["options"][:3]:
                print(f"      {o['id']:<34} score {o.get('score')!s:>5}  INR {o.get('price')}  "
                      f"{DIM}{'; '.join(o.get('reasons') or [])[:110]}{X}")
            self.say(short(cmp.get("recommendation") or "(no recommendation line)", 220))
            if not cmp.get("recommendation"):
                self.warn(f"compare_options({leg}) has no recommendation sentence")
            for o in cmp["options"]:
                if not (0 <= float(o.get("score", -1)) <= 100) or not o.get("reasons"):
                    self.warn(f"compare_options({leg}) option {o.get('id')} has score {o.get('score')} "
                              f"or empty reasons")
            picks[leg] = ids
        if len(picks["activities"]) < 2:
            raise StepFailed(f"compare_options(activities) gave fewer than 2 options: {picks['activities']}")

        self.judge("Book the recommended flights.")
        out_id, ret_id = picks["outbound"][0], picks["return"][0]
        res = await self.book_and_approve(trip_id, [out_id, ret_id], "Flights")
        bk = {"outbound": self.booking_for(res, out_id), "return": self.booking_for(res, ret_id)}
        self.judge("And the hotel.")
        stay_id = picks["stay"][0]
        res = await self.book_and_approve(trip_id, [stay_id], "Stay")
        bk["stay"] = self.booking_for(res, stay_id)
        # Re-rank activities now that travel is booked: options must fit the arrival and departure times.
        cmp = await self.tool("compare_options", trip_id=trip_id, leg="activities", top=3)
        self.say(short(cmp.get("recommendation") or "(no recommendation line)", 220))
        act_ids = self.option_ids(cmp)[:2]
        if len(act_ids) < 2:
            raise StepFailed(f"compare_options(activities) after booking travel gave < 2 options: {short(cmp, 300)}")
        for i, a in enumerate(act_ids, 1):
            self.judge(f"Add activity {i}.")
            res = await self.book_and_approve(trip_id, [a], f"Activity {i}")
            bk[f"act{i}"] = self.booking_for(res, a)
        print(f"   {DIM}bookings: {bk}{X}")

        print(f"\n{B}4. Change of mind 1: a better hotel{X}")
        self.judge("Make it a better hotel.")
        stays = await self.tool("search_stays", city="Goa", check_in=TRIP["start_date"], check_out=TRIP["end_date"])
        stays = stays if isinstance(stays, list) else (find(stays, "options", "stays", "results") or [])
        current = next((s for s in stays if s.get("id") == stay_id), None)
        cur_rating = float(current.get("rating") or 0) if current else 0.0
        if current is None:
            self.warn(f"booked stay {stay_id} is not in search_stays results for the same dates")
        # A sensible assistant upgrades within the budget, leaving room for an extra night later.
        summ = await self.tool("get_trip_summary", trip_id=trip_id)
        left = float(find(summ, "remaining") or 0) + float((current or {}).get("price") or 0)
        fits = lambda s: float(s.get("price") or 0) * 4 / 3 <= left * 0.8
        better = sorted((s for s in stays if s.get("id") != stay_id and float(s.get("rating") or 0) > cur_rating
                         and fits(s)), key=lambda s: (-float(s.get("rating") or 0), s.get("price") or 0))
        if not better:
            raise StepFailed(f"no stay rated above {cur_rating} among {len(stays)} results")
        new_stay = better[0]
        self.say(f"Upgrading {stay_id} (rated {cur_rating}) -> {new_stay['id']} {new_stay.get('name')} "
                 f"(rated {new_stay.get('rating')}, INR {new_stay.get('price')})")
        chg = await self.tool("change_booking", booking_id=bk["stay"], new_item_id=new_stay["id"])
        token = find(chg, "authorization_token", "token")
        if not token:
            raise StepFailed(f"change_booking returned no token: {short(chg, 300)}")
        self.say(short(find(chg, "summary") or chg, 220))
        res = await self.approve(token, "Hotel upgrade")
        bk["stay"] = self.booking_for(res, new_stay["id"])

        print(f"\n{B}5. Change of mind 2: come back on the 24th{X}")
        self.judge("Actually, come back on the 24th.")
        upd = await self.tool("update_trip", trip_id=trip_id, end_date="2026-12-24")
        affected = upd.get("affected_bookings") or []
        self.say(short(upd.get("next_step") or "(no next_step)", 200))
        slots = {a.get("slot"): a for a in affected}
        for a in affected:
            print(f"      affected {a.get('booking_id')} slot={a.get('slot')} reason={short(a.get('reason'), 80)} "
                  f"replacements={a.get('replacements')}")
        if set(slots) != {"return", "stay"}:
            self.fail(f"update_trip end_date 23->24 should affect exactly the return and the stay; "
                      f"got slots {sorted(map(str, slots))}")
        if (upd.get("trip") or {}).get("end_date") not in (None, "2026-12-24"):
            self.fail(f"update_trip saved end_date {(upd.get('trip') or {}).get('end_date')}, expected 2026-12-24")
        for slot in ("return", "stay"):
            a = slots.get(slot)
            if not a:
                continue
            if a.get("booking_id") != bk[slot]:
                self.warn(f"affected {slot} booking is {a.get('booking_id')}, expected {bk[slot]}")
            reps = a.get("replacements") or []
            if not reps:
                self.fail(f"no replacements suggested for the affected {slot}")
                continue
            pick = a.get("closest_match") or reps[0]  # like-for-like keeps the upgraded hotel tier
            chg = await self.tool("change_booking", booking_id=a["booking_id"], new_item_id=pick)
            token = find(chg, "authorization_token", "token")
            if not token:
                raise StepFailed(f"change_booking ({slot}) returned no token: {short(chg, 300)}")
            self.say(short(find(chg, "summary") or chg, 220))
            res = await self.approve(token, f"Move {slot}")
            bk[slot] = self.booking_for(res, pick)

        print(f"\n{B}6. Cancel one activity{X}")
        self.judge("Cancel the second activity.")
        can = await self.tool("cancel_booking", booking_id=bk["act2"])
        token = find(can, "authorization_token", "token")
        if not token:
            raise StepFailed(f"cancel_booking returned no token: {short(can, 300)}")
        self.say(short(find(can, "summary") or can, 220))
        await self.approve(token, "Cancel activity 2")

        print(f"\n{B}7. Does it all add up?{X}")
        self.judge("Does it all add up?")
        s = await self.tool("get_trip_summary", trip_id=trip_id)
        self.check_summary(s)

    def check_summary(self, s: dict) -> None:
        self.say(s.get("headline") or "(no headline)")
        for line in s.get("itinerary") or []:
            print(f"      {DIM}{short(line, 140)}{X}")
        m = s.get("money") or {}
        try:
            ch, rf, fe, net = (float(m[k]) for k in ("charges", "refunds", "fees", "net_spent"))
        except (KeyError, TypeError, ValueError):
            self.fail(f"money block missing charges/refunds/fees/net_spent: {short(m, 300)}")
        else:
            lhs = ch - rf + fe
            ok = abs(lhs - net) < 0.01
            print(f"      charges {ch:.2f} - refunds {rf:.2f} + fees {fe:.2f} = {lhs:.2f}  vs net_spent {net:.2f}"
                  f"  {G + 'OK' if ok else R + 'MISMATCH'}{X}")
            if not ok:
                self.fail(f"money equation broken: {ch} - {rf} + {fe} = {lhs} != net_spent {net}")
            if rf < 0:
                self.warn(f"refunds is negative ({rf}); contract says refunds is a positive number")
            if (tb := m.get("trip_budget")) is not None and (rem := m.get("remaining")) is not None:
                if abs(float(tb) - net - float(rem)) > 0.01:
                    self.fail(f"remaining {rem} != trip_budget {tb} - net_spent {net}")
            if float(m.get("trip_budget") or 0) != 40000:
                self.warn(f"trip_budget is {m.get('trip_budget')}, expected 40000")
        if m.get("within_budget") is not True:
            self.fail(f"within_budget is {m.get('within_budget')!r}, expected true")
        rec = s.get("reconciled") or {}
        if rec.get("balanced") is not True:
            self.fail(f"reconciled.balanced is {rec.get('balanced')!r}, expected true")
        if s.get("missing"):
            self.warn(f"summary still lists missing pieces: {s.get('missing')}")
        if s.get("pending_approvals"):
            self.warn(f"summary lists pending approvals: {short(s.get('pending_approvals'))}")
        changed = s.get("cancelled_or_changed") or []
        if len(changed) < 4:
            self.warn(f"cancelled_or_changed has {len(changed)} entries; expected 4 "
                      f"(hotel upgrade, return move, stay move, activity cancel)")
        itin = json.dumps(s.get("itinerary") or [])
        if not any(k in itin for k in ("2026-12-24", "24 Dec", "Dec 24", "24-Dec")):
            self.warn("itinerary does not mention the new return day (24 Dec)")


async def amain() -> int:
    print(f"{B}IF/GO judge rehearsal{X}  (Streamable HTTP, Host: {PUBLIC_HOST}, IFGO_SCENARIO=empty)")
    try:
        server = LiveServer(allowed_hosts=PUBLIC_HOST, scenario="empty").start()
    except HarnessError as e:
        print(f"{R}HARNESS: {e}{X}")
        return 2
    for n in server.notes:
        print(f"{Y}NOTE{X} {n}")
    r = None
    code = 0
    print(f"{DIM}server {server.base}, Host header {client_host(server)}{X}")
    try:
        async with mcp_client(server, client_host(server)) as client:
            r = Rehearsal(client)
            await r.run()
    except BaseException as e:  # connection refused, 421, protocol errors...
        if isinstance(e, KeyboardInterrupt):
            raise
        inner = leaf(e, HarnessError, StepFailed)
        if isinstance(inner, HarnessError):
            print(f"\n{R}HARNESS: {inner}{X}")
            code = 2
        elif isinstance(inner, StepFailed):
            print(f"\n{R}STOPPED: {inner}{X}")
            code = 1
        else:
            print(f"\n{R}CONNECTION/PROTOCOL FAILURE: {flatten_exc(e)}{X}\n  {diagnose(server, client_host(server))}")
            code = 1
    finally:
        log = server.log()
        server.cleanup()

    if "Traceback" in log:
        n = log.count("Traceback")
        print(f"\n{Y}WARN{X} server log contains {n} traceback(s); last one:")
        print(DIM + log[log.rfind("Traceback"):][:1500] + X)
        if r:
            r.warnings.append(f"server logged {n} traceback(s)")
    if r:
        if r.failures and code == 0:
            code = 1
        print(f"\n{B}Result:{X} {r.calls} calls, slowest {r.slowest[0] * 1000:.0f} ms ({r.slowest[1]}), "
              f"{len(r.failures)} failure(s), {len(r.warnings)} warning(s)")
        for f in r.failures:
            print(f"  {R}FAIL{X} {f}")
        for w in r.warnings:
            print(f"  {Y}WARN{X} {w}")
    print(f"{G + B}PASS{X}" if code == 0 else f"{R + B}FAIL (exit {code}){X}")
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(amain()))
