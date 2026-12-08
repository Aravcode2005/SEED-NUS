"""Scripted end-to-end demo of IF/GO over a real MCP stdio connection.

It plays the role an MCP assistant (Claude) would play: it launches the IF/GO
server as a subprocess, calls only MCP tools, and "asks the traveller" before
approving any money-moving action (auto-yes unless --interactive).

    python demo.py               # auto-approve
    python demo.py --interactive # you type y/n for every approval
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile

from mcp import Client, StdioServerParameters

INTERACTIVE = "--interactive" in sys.argv
B, DIM, G, Y, R, C, X = "\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[0m"
COLOR = {"BOOK_NOW": G, "HOLD_REFUNDABLE": C, "WAIT": Y, "KEEP": G, "SKIP_CONFLICT": R,
         "OVER_BUDGET": R, "CANCEL_RECOMMENDED": R, "NO_AVAILABILITY": R, "CLOSED": DIM}


def say(who: str, text: str) -> None:
    tag = f"{B}{C}Traveller{X}" if who == "user" else f"{B}{G}IF/GO{X}"
    print(f"\n{tag}: {text}")


def step(title: str) -> None:
    print(f"\n{B}{'=' * 70}\n {title}\n{'=' * 70}{X}")


class Agent:
    def __init__(self, client: Client):
        self.c = client

    async def call(self, tool: str, **args) -> dict:
        res = await self.c.call_tool(tool, args)
        if getattr(res, "is_error", False) or getattr(res, "isError", False):
            raise RuntimeError(f"{tool} failed: {res.content[0].text}")
        data = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
        if data is None:
            data = json.loads(res.content[0].text)
        if isinstance(data, dict) and set(data) == {"result"}:
            data = data["result"]
        print(f"{DIM}  -> mcp.call_tool({tool}, {json.dumps(args)}){X}")
        if isinstance(data, dict) and "error" in data:
            print(f"{R}  !! {data['error']}{X}")
        return data

    def show_plan(self, plan: dict) -> None:
        b = plan["budget"]
        print(f"  Budget: {b['net_spent']:.0f} spent of {b['total_budget']:.0f} "
              f"({b['remaining']:.0f} left)")
        for t in plan["trips"]:
            col = COLOR.get(t["verdict"], "")
            print(f"  {col}{B}{t['verdict']:<18}{X} {t['trip_id']:<6} {t['title']} [{t['status']}, p{t['priority']}]")
            for r in t["reasons"]:
                print(f"  {'':<18}   - {r}")
        for c in plan.get("conflicts", []):
            print(f"  {Y}conflict:{X} {c['higher_priority']} beats {c['lower_priority']} ({c['dates']})")

    async def approve_flow(self, auth: dict) -> dict | None:
        if "error" in auth:
            return None
        say("agent", f"I need your OK for this: {auth['summary']}")
        if INTERACTIVE:
            ok = input("  approve? [y/N] ").strip().lower() == "y"
        else:
            ok = True
            say("user", "Yes, go ahead.")
        if not ok:
            await self.call("reject_action", authorization_token=auth["authorization_token"])
            say("agent", "Okay, discarded. Nothing was charged.")
            return None
        res = await self.call("approve_action", authorization_token=auth["authorization_token"])
        if res.get("result") == "SUCCESS":
            ids = ", ".join(f"{b['id']}:{b['inventory_id']}:{b['status']}" for b in res["bookings"])
            say("agent", f"Done and verified against the booking database ({ids}). "
                         f"Ledger balanced: {res['reconciliation']['balanced']}. "
                         f"Remaining budget {res['budget']['remaining']:.0f}.")
        else:
            say("agent", f"{R}Verification failed: {res.get('problems') or res}{X}")
        return res


async def main() -> None:
    db = os.path.join(tempfile.mkdtemp(prefix="ifgo-"), "demo.db")
    params = StdioServerParameters(command=sys.executable, args=["-m", "ifgo.server"],
                                   env={**os.environ, "IFGO_DB": db},
                                   cwd=os.path.dirname(os.path.abspath(__file__)))
    async with Client(params) as client:
        a = Agent(client)
        tools = await client.list_tools()
        print(f"{DIM}Connected to IF/GO MCP server, {len(tools.tools)} tools: "
              f"{', '.join(t.name for t in tools.tools)}{X}")

        step("1. Three uncertain trips, one shared budget")
        say("user", "What's going on with my travel?")
        st = await a.call("get_status")
        for t in st["trips"]:
            print(f"  {t['id']:<6} {t['title']:<32} {t['start_date']}..{t['end_date']} "
                  f"condition={t['condition_event'] or '-'} ({t['condition_status']})")
        plan = await a.call("evaluate_portfolio")
        a.show_plan(plan)
        say("agent", "The Mumbai interview is confirmed and fits the budget, so book it now. "
                     "Bangalore and Pune both depend on news you don't have yet and their dates overlap.")

        step("2. Book the confirmed interview (needs your approval)")
        await a.approve_flow(await a.call("request_booking", trip_id="T-MUM"))

        step("3. News: hackathon selection confirmed -> Bangalore becomes eligible")
        say("user", "I got selected for the Bangalore hackathon finals!")
        plan = await a.call("set_event_status", event_key="hackathon_selection", status="confirmed")
        print(f"  status changes: {plan['status_changes']}")
        a.show_plan(plan)
        say("agent", "Congrats! Pune overlaps and ranks higher but is still pending, "
                     "so I'll book Bangalore on fully refundable fares.")
        await a.approve_flow(await a.call("request_booking", trip_id="T-BLR"))

        step("4. News: paper accepted -> overlapping Bangalore trip reconsidered")
        say("user", "My paper got accepted at the Pune conference.")
        plan = await a.call("set_event_status", event_key="paper_acceptance", status="confirmed")
        a.show_plan(plan)
        blr = next(t for t in plan["trips"] if t["trip_id"] == "T-BLR")
        say("agent", f"Pune ranks higher and the dates clash. Cancelling Bangalore gets back "
                     f"{blr.get('refund_estimate', 0):.0f}, which pays for Pune.")
        await a.approve_flow(await a.call("request_cancellation", trip_id="T-BLR"))
        await a.approve_flow(await a.call("request_booking", trip_id="T-PUN"))

        step("5. Modify a confirmed booking")
        say("user", "Can I fly back from Mumbai instead of taking the overnight train?")
        mum = await a.call("explain_trip", trip_id="T-MUM")
        train = next((b for b in mum["bookings"] if b["inventory_id"] == "TR-MD-202" and b["status"] == "confirmed"),
                     None)
        if train:
            await a.approve_flow(await a.call("request_modification", booking_id=train["id"],
                                              new_inventory_id="FL-MD-103"))
        else:  # the traveller declined the Mumbai booking earlier, so there is no train to swap
            say("agent", "There's no confirmed Mumbai return train to swap, so nothing to change here.")

        step("6. Financial reconciliation and audit trail")
        say("user", "Where did my money go?")
        rec = await a.call("reconcile")
        for t in rec["per_trip"]:
            print(f"  {t['trip_id']:<6} {t['title']:<32} {t['status']:<10} net {t['net_spent']:>8.0f} "
                  f"/ cap {t['budget_cap']:.0f}")
        print(f"  active bookings {rec['active_bookings_value']:.0f} + fees lost {rec['fees_lost']:.0f} "
              f"= ledger {rec['ledger_net']:.0f}  -> balanced={rec['balanced']}")
        for e in await a.call("get_ledger"):
            print(f"  {DIM}#{e['id']:<3} {e['entry_type']:<7} {e['amount']:>9.0f}  {e['trip_id']:<6} {e['note']}{X}")
        exp = await a.call("explain_trip", trip_id="T-BLR")
        if exp.get("decision_history"):
            say("agent", "Latest reasoning on Bangalore: " + " ".join(exp["decision_history"][0]["reasons"]))


if __name__ == "__main__":
    asyncio.run(main())
