# IF/GO: Conditional Travel Commitments Through an Autonomous AI Agent

**SEED Hackathon 2026 · Team hexShadows · Theme: The Age of Autonomy · Sub-theme: No Screens**

Travel apps assume you already know *when, where and why* you are travelling. Real plans
depend on things outside your control: an internship selection, a paper acceptance, a manager's
approval. If you book early, you risk cancellation fees. If you wait, prices go up.

IF/GO lets you describe a trip **and the condition under which it should happen**. An autonomous
agent then manages a whole **portfolio of possible trips**: it watches the conditions, detects date
clashes and budget problems, decides *book now / hold refundable / wait / skip / cancel*, and
carries out bookings, changes and cancellations through **MCP tools**. The traveller just
talks to their assistant and never opens an app.

```
 Traveller ── "I got selected for the hackathon!" ──▶  MCP assistant (Claude, etc.)
                                                          │  typed MCP tool calls
                                                          ▼
 ┌──────────────────────────── IF/GO MCP server ────────────────────────────┐
 │ 1. Conditional Commitment Engine   trips + events (pending/confirmed/...)│
 │ 2. Multi-Scenario Decision Engine  priorities · conflicts · budget ·     │
 │                                    cancellation risk · price trends      │
 │ 3. Authorised Execution            request → traveller approves → execute│
 │                                    → read-back verification               │
 │ 4. Ledger & Reconciliation         charges · refunds · fees · audit log  │
 └───────────────────────────────── SQLite ─────────────────────────────────┘
                     simulated flight / train / hotel providers
```

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"    / python -m pip install -e ".[dev]"

python -m pytest -q            # 11 tests
.venv/bin/python demo.py       # full scripted scenario over a real MCP stdio connection
.venv/bin/python demo.py --interactive   # you approve or decline each money-moving action
```

### Connect a real assistant (the "no screens" part)

**Claude Code**
```bash
claude mcp add ifgo -- "$PWD/.venv/bin/ifgo-server"
```

**Claude Desktop**: add this to `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "ifgo": { "command": "/ABSOLUTE/PATH/TO/SEED-official/.venv/bin/ifgo-server" }
  }
}
```

**Over HTTP** (any MCP client): `.venv/bin/ifgo-server --http`, which serves at `http://localhost:8000/mcp`.

Then just talk to it:

> "What's the status of my trips?" → "I got selected for the Bangalore hackathon!" →
> "OK, book it." → "My paper got accepted too, what now?" → "Fly me back from Mumbai instead of the train." →
> "Where did my money go?"

The database lives at `./ifgo.db` (override with the `IFGO_DB` environment variable) and is
seeded with the demo scenario on first run. The `reset_demo` tool restores it.

## Demo scenario

A student in Delhi has a ₹30,000 travel budget and three possible trips:

| Trip | Dates | Priority | Condition |
|---|---|---|---|
| Internship interview, Mumbai | 10–12 Dec | 5 | none (confirmed) |
| Systems conference, Pune | 19–21 Dec | 4 | paper accepted (40% likely) |
| Hackathon finals, Bangalore | 18–20 Dec | 3 | selected (60% likely) |

Pune and Bangalore overlap. What `demo.py` shows:

1. **Initial plan.** Mumbai is `BOOK_NOW`. Pune is `WAIT` (expected loss from waiting ₹437 vs ₹981 for
   holding a refundable booking). Bangalore is `WAIT` because a higher-priority overlapping trip is pending.
2. **The traveller approves the Mumbai booking.** The server writes it, reads the records back, and reconciles the ledger.
3. **Hackathon selection confirmed.** Bangalore moves from `waiting` to `eligible` and becomes `BOOK_NOW`. Because Pune
   could still take those dates, the engine picks the **fully refundable** itinerary.
4. **Paper accepted.** Pune now outranks the booked Bangalore trip, so the engine returns `CANCEL_RECOMMENDED`
   (refund ₹12,960, fee ₹2,240). It counts that refund as available money and Pune becomes `BOOK_NOW`.
   Both actions are approved and verified.
5. **Modification.** The Mumbai return train is swapped for a flight, with the fee and price difference shown before approval.
6. **Reconciliation.** Active bookings + fees lost = ledger net (balanced). Each trip's spend is shown against its cap,
   along with a full ledger and the reasons behind every decision.

## How the decision engine works

Trips are evaluated in two passes, highest priority first, and every verdict comes with
plain-language reasons (stored in `decisions` for `explain_trip`):

* **Booked trips:** `CANCEL_RECOMMENDED` if the condition was rejected or a higher-priority
  overlapping trip is going ahead. Otherwise `KEEP`. Expected refunds are passed on to pass 2.
* **Unbooked trips:**
  * `SKIP_CONFLICT`: a higher-priority overlapping trip is eligible or booked.
  * `OVER_BUDGET`: the cheapest full itinerary (outbound + return + hotel) is more than
    `min(trip cap, remaining − reserved for higher-priority trips + expected refunds)`.
  * Eligible → `BOOK_NOW` (switches to the refundable itinerary if a stronger overlapping trip is still pending).
  * Pending → compare expected losses with likelihood *p*:
    * hold refundable now: `(1−p)·cancellation fees + p·refundable premium`
    * wait: `p·expected price rise` (×1.25 when seats are scarce)

    and pick `HOLD_REFUNDABLE` or `WAIT`.

## Safety and auditability

* **Two-step money actions.** `request_booking`, `request_cancellation` and `request_modification` only create
  an authorization token and a human-readable summary. Nothing moves until `approve_action(token)`, which the
  server instructions tell the assistant to call only after the traveller explicitly agrees. Tokens are single-use
  and can be rejected.
* **Atomic execution.** Each approved action runs in one SQLite transaction. If anything fails (for example, the
  item sold out between request and approval), everything rolls back and nothing is charged.
* **Read-back verification.** After it commits, the server re-reads the affected bookings and re-runs ledger
  reconciliation. It returns `SUCCESS` only if both match.
* **Append-only ledger.** Charges, refunds and fees are recorded separately, so every rupee can be traced.

## MCP tools

| Area | Tools |
|---|---|
| Portfolio | `get_status`, `create_trip`, `set_event_status`, `update_event_likelihood`, `set_total_budget`, `evaluate_portfolio`, `detect_conflicts`, `explain_trip` |
| Inventory | `search_inventory` |
| Execution | `request_booking`, `request_cancellation`, `request_modification`, `approve_action`, `reject_action`, `list_pending_approvals` |
| Finance | `get_ledger`, `reconcile` |
| Demo | `reset_demo` · resource `ifgo://status` · prompt `plan_my_travel` |

## Design

See [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md) for architecture, data model, decision algorithm, sequence diagrams and failure modes.

## Project layout

```
ifgo/db.py       SQLite schema and connection
ifgo/engine.py   commitment engine, decision engine, execution, reconciliation (no MCP dependency)
ifgo/server.py   MCP server (typed tools, instructions for the assistant)
ifgo/seed.py     simulated providers and the demo scenario
demo.py          scripted end-to-end run as an MCP client over stdio
tests/           pytest suite
```

All providers are simulated and no real money moves.
