
# IF/GO: Conditional Travel Commitments Through an Autonomous AI Agent

**SEED Hackathon 2026 · Team hexShadows · Theme: The Age of Autonomy · Sub-theme: No Screens**

Travel apps assume you already know *when, where and why* you are travelling. Real plans
depend on things outside your control: an internship selection, a paper acceptance, a manager's
approval. If you book early, you risk cancellation fees. If you wait, prices go up.

IF/GO lets you describe the trip **and the condition under which it should happen**. An autonomous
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
      simulated market (ifgo/market.py): flights, trains, stays and activities
      for ~85 Indian and world cities, generated deterministically on demand
```

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"    / python -m pip install -e ".[dev]"

python -m pytest -q                      # unit, spec and MCP-layer tests
python -m pytest tests/blackbox -v        # live: judge rehearsal + error fuzzer over Streamable HTTP
python scripts/rehearsal.py               # the finale script, timed, with a readable transcript
python scripts/fuzz_errors.py             # every tool with bad inputs: plain errors, never a crash
.venv/bin/python demo.py                  # the conditional-trips story over a real MCP stdio connection
.venv/bin/python demo.py --interactive    # you approve or decline each money-moving action
```

### Hosted endpoint (what the jury connects to)

```bash
# any always-on host (no sleeping free tier: a cold start breaks the few-seconds rule)
docker build -t ifgo .
docker run -p 8000:8000 -e PORT=8000 -e IFGO_ALLOWED_HOSTS=your.domain -v ifgo-data:/data ifgo
```

| Variable | Value | Why |
|---|---|---|
| `PORT` | set by the platform | listening port; binds `0.0.0.0` when set |
| `IFGO_ALLOWED_HOSTS` | your domain (comma-separated) or `*` | accept the public Host header on `/mcp` and `/api` (unset = localhost only) |
| `IFGO_SCENARIO` | `empty` | judges start with no trips; budget follows trips (`auto` mode) |
| `IFGO_SMTP_HOST` … `IFGO_SMTP_FROM` | optional | deliver `email_confirmation` over SMTP; unset = saved in the outbox as `simulated` |
| `IFGO_DB` | `/data/ifgo.db` | database path; seeded once, never wiped on restart |

MCP is served **stateless** at `https://your.domain/mcp` (Streamable HTTP, no login), so a restart never
breaks a connected assistant. `GET /healthz` is a liveness probe. Judges add it with
`claude mcp add --transport http ifgo https://your.domain/mcp`, or paste
[`deploy/mcp-config.json`](deploy/mcp-config.json) into their client.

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

**Over HTTP** (any MCP client): `python -m ifgo.web` serves MCP at `http://localhost:8000/mcp`, plus the API and UI.

Then just talk to it. The finale script (No Screens):

> "Plan a trip from Mumbai to Goa, 20 to 23 December, budget 40,000. I like beaches and morning flights." →
> "Book the flights, a stay and two beach activities." → "Make it a better hotel." →
> "Actually, come back on the 24th." → "Cancel the second activity." → "Does it all add up?"

Or the conditional story: "I got selected for the Bangalore hackathon!" → "My paper got accepted too, what now?"

The database lives at `./ifgo.db` (override with `IFGO_DB`) and is seeded once with `IFGO_SCENARIO`
(`student_demo` locally, `empty` when hosted). `reset_demo_data(scenario)` starts fresh.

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
* **Append-only ledger.** Charges, refunds and fees are recorded separately, so every rupee can be traced:
  `get_trip_summary` states `charges − refunds + fees = net spent` against the trip budget, plus the global
  reconciliation (ledger = active bookings + fees lost).
* **Audit log of every tool call.** Each MCP tool call the assistant makes is appended to the `audit_log`
  table: tool name, arguments, whether it returned an error, the result (first 4,000 characters) and how long it
  took. It survives `reset_demo_data`, so you can always replay exactly what the AI did.
* **Slot guard.** A trip holds one outbound, one return, one stay and each activity once. A second stay or the
  same activity is refused with "already booked" inside the approval transaction; nothing is charged.
* **No silent changes.** `update_trip` never moves money: it lists the bookings that no longer fit, with
  replacement ids, and the assistant uses `change_booking` / `cancel_booking`, each approved.
* **Plain errors.** Every tool returns data or `{"error": "..."}` in plain words (bad ids, bad dates, missing
  arguments), never a stack trace. Checked by `scripts/fuzz_errors.py` (200+ bad inputs).

## MCP tools

| Area | Tools |
|---|---|
| Plan | `create_trip`, `update_trip`, `set_preferences`, `get_status`, `explain_trip` |
| Search (simulated market) | `search_flights`, `search_stays`, `search_activities`, `search_inventory` |
| Recommend | `compare_options` (score 0–100 + reasons + "A beats B because…"), `evaluate_portfolio`, `detect_conflicts` |
| Conditions | `set_event_status`, `update_event_likelihood` |
| Book / change / cancel | `book_item`, `change_booking`, `cancel_booking` (and the package forms `request_booking`, `request_modification`, `request_cancellation`) → `approve_action` / `reject_action`, `list_pending_approvals` |
| Money | `get_trip_summary`, `get_ledger`, `reconcile`, `set_total_budget` |
| Group travel | `add_traveller` / `remove_traveller` (each person's own preferences, merged for the trip), `split_costs` (even or by shares, from the ledger, exact to the paisa), `email_confirmation` / `list_emails` |
| Reset | `reset_demo_data` · resource `ifgo://status` · prompt `plan_my_travel` |

### Group travel (stretch goals)

* **Group preferences.** `add_traveller` stores each person's preferences on the trip. The trip's ranking
  uses their merge: refundable if anyone needs it, the majority departure time (no preference on a tie),
  one transport mode only if nobody disagrees, the strictest hotel rating and nightly cap, and every
  interest with shared ones first. `how_merged` explains each choice in one sentence to read out.
  `set_preferences` on a group trip sets trip-wide choices that join the merge.
* **Split costs.** `split_costs` divides what the trip really cost (charges − refunds + fees) evenly or by
  shares (`{"Asha": 2, "Ben": 1}`), in whole paise, so the shares always add up exactly. The trip
  summary includes the split for group trips.
* **Email confirmations.** `email_confirmation` sends the day-by-day itinerary, booking ids, money check
  and who pays what to the travellers (or the given addresses). Every email is recorded in the outbox
  (`list_emails`). Set `IFGO_SMTP_HOST`, `IFGO_SMTP_PORT` (587), `IFGO_SMTP_USER`, `IFGO_SMTP_PASSWORD`
  and `IFGO_SMTP_FROM` to deliver over SMTP (STARTTLS); without them the email is kept in the outbox
  and reported as `simulated`.

## Design

See [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md) for architecture, data model, decision algorithm, sequence diagrams and failure modes.

## Project layout

```
ifgo/db.py       SQLite schema, connection and in-place migration
ifgo/group.py    group travel: travellers + merged preferences, cost split, email confirmations
ifgo/engine.py   commitment engine, decision engine, slots, compare, update_trip, summary (no MCP dependency)
ifgo/market.py   deterministic simulated market for any city (city table, price models)
ifgo/server.py   MCP server (typed tools, voice-first instructions, plain errors)
ifgo/web.py      Streamable HTTP /mcp + JSON /api + UI; host allowlist; $PORT
ifgo/seed.py     scenarios: empty (hosted) and student_demo
demo.py          scripted conditional-trips run as an MCP client over stdio
scripts/         rehearsal.py (finale over HTTP), fuzz_errors.py (bad inputs, host checks)
tests/           unit, spec (test_spec_codex.py), MCP layer, blackbox (live)
deploy/          MCP config file for judges
```

All providers are simulated and no real money moves: the assistant is told never to claim real tickets
were issued. Roadmap: live airline data (Duffel), payments (Razorpay; needs a screen), multi-user login,
integer paise.
# SEED-NUS
This is the final working copy of the IF/GO@SEED Hackathon
