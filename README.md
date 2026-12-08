<div align="center">

# IF/GO

**Conditional travel commitments, run by an AI agent you only talk to.**

[![SEED Hackathon 2026](https://img.shields.io/badge/SEED_Hackathon-2026-4285F4?style=for-the-badge)](#)
[![Team hexShadows](https://img.shields.io/badge/Team-hexShadows-EA4335?style=for-the-badge)](#team)
[![Theme](https://img.shields.io/badge/Theme-The_Age_of_Autonomy-FBBC04?style=for-the-badge)](#)
[![No Screens](https://img.shields.io/badge/Sub--theme-No_Screens-34A853?style=for-the-badge)](#)

[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-33_tools-8A2BE2?style=flat-square)](#mcp-tools)
[![SQLite](https://img.shields.io/badge/SQLite-ledger-003B57?style=flat-square&logo=sqlite&logoColor=white)](ifgo/db.py)
[![React](https://img.shields.io/badge/React_19-dashboard-61DAFB?style=flat-square&logo=react&logoColor=black)](frontend/)
[![Docker](https://img.shields.io/badge/Docker-one_image-2496ED?style=flat-square&logo=docker&logoColor=white)](Dockerfile)
[![Tests](https://img.shields.io/badge/tests-202_passing-34A853?style=flat-square)](#tests)
[![License](https://img.shields.io/badge/License-AGPL_v3-EA4335?style=flat-square)](LICENSE)

[Quick start](#quick-start) · [Talking to it](#talking-to-it) · [How it decides](#how-it-decides) · [Safety](#safety) · [Tools](#mcp-tools) · [Hosting](#hosting) · [Design doc](docs/SYSTEM_DESIGN.md)

</div>

---

## Why

A lot of travel depends on news you don't have yet: an internship selection, a paper acceptance, a manager's sign-off. Book early and you pay cancellation fees if it falls through. Wait and the fare goes up. Travel apps assume you already know when, where and why you're going.

IF/GO takes the trip **and the condition it depends on**. It keeps a portfolio of possible trips, watches each condition, spots date clashes and budget problems, and for every trip decides one of:

<div align="center">

![BOOK_NOW](https://img.shields.io/badge/BOOK__NOW-34A853?style=for-the-badge)
![HOLD_REFUNDABLE](https://img.shields.io/badge/HOLD__REFUNDABLE-4285F4?style=for-the-badge)
![WAIT](https://img.shields.io/badge/WAIT-FBBC04?style=for-the-badge)
![SKIP_CONFLICT](https://img.shields.io/badge/SKIP__CONFLICT-9AA0A6?style=for-the-badge)
![CANCEL_RECOMMENDED](https://img.shields.io/badge/CANCEL__RECOMMENDED-EA4335?style=for-the-badge)

</div>

Then it books, changes and cancels through MCP tools, with the traveller saying yes before any money moves. The traveller talks to their assistant (Claude or any MCP client) and never opens an app.

> [!IMPORTANT]
> The market is simulated: flights, trains, stays and activities for about 85 Indian and world cities, generated deterministically. No real tickets are issued and no real money moves.

## Architecture

```mermaid
flowchart LR
    T(["Traveller<br/>(voice)"]) <--> A["MCP assistant<br/>Claude or any client"]
    B(["Traveller<br/>(browser, optional)"]) <--> UI["React dashboard"]

    A <-->|"MCP · Streamable HTTP /mcp"| S["MCP server<br/>server.py · 33 tools"]
    UI <-->|"REST JSON /api"| W["REST API<br/>web.py"]

    subgraph CORE["Core engine · engine.py + group.py"]
        direction TB
        C1["Conditional commitments<br/>trips + events"]
        C2["Decision engine<br/>priority · conflicts · budget · risk"]
        C3["Authorised execution<br/>request → approve → verify"]
        C4["Ledger + reconciliation"]
    end

    S --> CORE
    W --> CORE
    CORE <--> DB[("SQLite<br/>trips · bookings · ledger<br/>decisions · audit log")]
    CORE <--> M["Simulated market<br/>market.py"]

    classDef person fill:#FEF7E0,stroke:#FBBC04,stroke-width:2px,color:#202124
    classDef door fill:#E8F0FE,stroke:#4285F4,stroke-width:2px,color:#202124
    classDef brain fill:#E6F4EA,stroke:#34A853,stroke-width:2px,color:#202124
    classDef store fill:#FCE8E6,stroke:#EA4335,stroke-width:2px,color:#202124
    class T,B person
    class A,UI,S,W door
    class C1,C2,C3,C4 brain
    class DB,M store
```

The assistant and the dashboard are two front doors to the same engine. Everything is stored in one SQLite file.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/python demo.py                  # conditional-trips story over a real MCP stdio connection
.venv/bin/python demo.py --interactive    # same, but you approve or decline each money-moving step
.venv/bin/python -m ifgo.web              # MCP at :8000/mcp, plus the REST API and dashboard
```

| To | Run |
|---|---|
| run the tests | `python -m pytest -q` |
| run the live tests over HTTP | `python -m pytest tests/blackbox -v` |
| rehearse the finale (timed, with transcript) | `python scripts/rehearsal.py` |
| send bad inputs to every tool | `python scripts/fuzz_errors.py` |

The database is `./ifgo.db` (override with `IFGO_DB`), seeded once from `IFGO_SCENARIO`: `student_demo` locally, `empty` when hosted. `reset_demo_data` starts over.

## Talking to it

**Connect an assistant**

<table>
<tr><th>Claude Code</th><th>Claude Desktop</th><th>Hosted server</th></tr>
<tr>
<td>

```bash
claude mcp add ifgo -- \
  "$PWD/.venv/bin/ifgo-server"
```

</td>
<td>

`claude_desktop_config.json`:

```json
{"mcpServers": {"ifgo": {
  "command": "/ABS/PATH/.venv/bin/ifgo-server"
}}}
```

</td>
<td>

```bash
claude mcp add --transport http \
  ifgo https://<domain>/mcp
```

</td>
</tr>
</table>

**The finale script.** A judge plans a trip out loud, changes their mind twice, cancels something and checks the money:

> "Plan a trip from Mumbai to Goa, 20 to 23 December, budget 40,000. I like beaches and morning flights."
> "Book the flights, a stay and two beach activities."
> "Make it a better hotel."
> "Actually, come back on the 24th."
> "Cancel the second activity."
> "Does it all add up?"

**The conditional part.** "I got selected for the Bangalore hackathon!" and later "My paper got accepted too, what now?" Each piece of news re-plans every trip. The demo scenario below walks through it.

## Demo scenario

A student in Delhi has ₹30,000 and three possible trips. Pune and Bangalore overlap.

| Trip | Dates | Priority | Depends on |
|---|---|:---:|---|
| Internship interview, Mumbai | 10–12 Dec | 5 | nothing (confirmed) |
| Systems conference, Pune | 19–21 Dec | 4 | paper accepted (40% likely) |
| Hackathon finals, Bangalore | 18–20 Dec | 3 | selected (60% likely) |

What `demo.py` shows:

1. **Initial plan.** Mumbai is `BOOK_NOW`. Pune is `WAIT`: waiting costs ₹437 in expectation, holding a refundable booking ₹981. Bangalore is `WAIT` because a higher-priority overlapping trip is still pending.
2. **Mumbai approved.** The server writes it, reads it back and reconciles the ledger.
3. **Hackathon selection confirmed.** Bangalore becomes `BOOK_NOW`. Pune could still take those dates, so it picks fully refundable fares.
4. **Paper accepted.** Pune outranks Bangalore: `CANCEL_RECOMMENDED` for Bangalore (refund ₹12,960, fee ₹2,240), and that refund is counted toward booking Pune.
5. **Modification.** Mumbai's return train is swapped for a flight, with the fee and the difference read out first.
6. **Reconciliation.** Active bookings + fees lost = ledger net.

## How it decides

The decision engine is plain rules, not an LLM, so a verdict is repeatable and always comes with reasons (stored in `decisions`, read back with `explain_trip`). Trips are checked highest priority first: booked trips in a first pass, unbooked ones in a second.

```mermaid
flowchart TD
    START(["Each trip, highest priority first"]) --> BK{"Already booked?"}
    BK -- yes --> RJ{"Condition rejected, or a<br/>stronger overlapping trip<br/>going ahead?"}
    RJ -- yes --> CR["CANCEL_RECOMMENDED<br/>refund counts as freed money"]
    RJ -- no --> KP["KEEP"]
    BK -- no --> OV{"Stronger overlapping trip<br/>eligible or booked?"}
    OV -- yes --> SK["SKIP_CONFLICT"]
    OV -- no --> AV{"Itinerary available?"}
    AV -- no --> NA["NO_AVAILABILITY"]
    AV -- yes --> BU{"Cheapest fits the trip cap<br/>and the remaining budget?"}
    BU -- no --> OB["OVER_BUDGET"]
    BU -- yes --> EL{"Condition met?"}
    EL -- yes --> BN["BOOK_NOW<br/>refundable if a stronger trip is pending"]
    EL -- pending --> EV{"Is holding cheaper<br/>than waiting?"}
    EV -- yes --> HR["HOLD_REFUNDABLE"]
    EV -- no --> WT["WAIT"]

    classDef green fill:#E6F4EA,stroke:#34A853,stroke-width:2px,color:#202124
    classDef blue fill:#E8F0FE,stroke:#4285F4,stroke-width:2px,color:#202124
    classDef yellow fill:#FEF7E0,stroke:#FBBC04,stroke-width:2px,color:#202124
    classDef red fill:#FCE8E6,stroke:#EA4335,stroke-width:2px,color:#202124
    classDef grey fill:#F1F3F4,stroke:#9AA0A6,stroke-width:2px,color:#202124
    class KP,BN green
    class HR blue
    class WT,OB yellow
    class CR red
    class SK,NA grey
```

For a pending trip, with *p* the traveller's own estimate that the news will be good:

| Option | Expected loss |
|---|---|
| hold a refundable booking now | `(1 − p) × cancellation fees + p × refundable premium` |
| wait for the news | `p × expected price rise`, × 1.25 when 4 or fewer seats are left |

The cheaper one wins. Each `BOOK_NOW` or `HOLD_REFUNDABLE` reserves its money as the engine goes down the list, so a lower-priority trip can't spend what a higher one needs.

## Safety

The rule is simple: money only moves after the traveller says yes, and the assistant only says "done" after the database proves it.

```mermaid
sequenceDiagram
    autonumber
    actor T as Traveller
    participant A as Assistant
    participant S as IF/GO
    participant D as SQLite

    T->>A: "Book the Goa flights"
    A->>S: book_item(trip, items)
    S->>D: save pending authorization + summary
    S-->>A: token + summary (total, fees, non-refundable fares)
    A->>T: reads the summary, asks for a yes
    T->>A: "Yes, go ahead"
    A->>S: approve_action(token)
    rect rgb(230, 244, 234)
    S->>D: BEGIN IMMEDIATE
    S->>D: check token, seats, stale quote, slot
    S->>D: write bookings + ledger
    S->>D: read back + reconcile
    end
    alt all checks pass
        S-->>A: SUCCESS
    else any check fails
        S->>D: ROLLBACK
        S-->>A: plain-words error, nothing charged
    end
```

| Guard | How |
|---|---|
| **Consent** | `book_item`, `change_booking`, `cancel_booking` and the `request_*` tools only create a single-use token and a summary. Nothing happens until `approve_action`; `reject_action` throws the token away. |
| **Atomic execution** | One approval is one SQLite transaction. If anything fails (the seat sold out, say), all of it rolls back. |
| **Read-back** | After writing, the server re-reads the bookings and reconciles the ledger inside the same transaction before it returns `SUCCESS`. |
| **Append-only ledger** | Charges, refunds and fees are separate rows. `charges − refunds + fees = net spent`, and the ledger total = active bookings + fees lost. |
| **Audit log** | Every MCP tool call goes into `audit_log`: tool, arguments, ok or error, result (first 4,000 characters), duration. It is kept across `reset_demo_data`. |
| **Slot guard** | One outbound, one return, one stay and each activity once per trip. A duplicate is refused inside the transaction. |
| **Stale quotes** | A quote carries a fingerprint of the trip. If the trip changed before approval, the quote is refused. |
| **No silent changes** | `update_trip` never moves money. It lists bookings that no longer fit, with replacements, and each change is approved on its own. |
| **Plain errors** | Every tool returns data or `{"error": "..."}` in plain words. `scripts/fuzz_errors.py` checks this with 200+ bad inputs. |

## MCP tools

33 tools, plus the resource `ifgo://status` and the prompt `plan_my_travel`.

| Area | Tools |
|---|---|
| Plan | `create_trip` `update_trip` `set_preferences` `get_status` `explain_trip` |
| Search (simulated) | `search_flights` `search_stays` `search_activities` `search_inventory` |
| Recommend | `compare_options` (score 0–100, reasons, "A beats B because…") `evaluate_portfolio` `detect_conflicts` |
| Conditions | `set_event_status` `update_event_likelihood` |
| Book, change, cancel | `book_item` `change_booking` `cancel_booking` `request_booking` `request_modification` `request_cancellation` |
| Consent | `approve_action` `reject_action` `list_pending_approvals` |
| Money | `get_trip_summary` `get_ledger` `reconcile` `set_total_budget` |
| Group travel | `add_traveller` `remove_traveller` `split_costs` `email_confirmation` `list_emails` |
| Reset | `reset_demo_data` |

<details>
<summary><b>Group travel</b></summary>

* **Merged preferences.** `add_traveller` stores each person's preferences and the trip ranks options by their merge: refundable if anyone needs it, the majority departure time (none on a tie), one transport mode only if nobody disagrees, the strictest hotel rating and nightly cap, and every interest with shared ones first. `how_merged` explains each choice in a sentence the assistant can read out.
* **Splitting costs.** `split_costs` divides what the trip actually cost (charges − refunds + fees) evenly or by shares, e.g. `{"Asha": 2, "Ben": 1}`, in whole paise so the shares always add up.
* **Confirmation emails.** `email_confirmation` sends the itinerary, booking ids, money check and the split. Every email is kept in the outbox (`list_emails`). Without SMTP settings it stays there marked `simulated`.

</details>

## Hosting

```bash
docker build -t ifgo .
docker run -p 8000:8000 -e PORT=8000 -e IFGO_ALLOWED_HOSTS=your.domain -v ifgo-data:/data ifgo
```

| Variable | Value | Why |
|---|---|---|
| `PORT` | set by the platform | listening port; binds `0.0.0.0` when set |
| `IFGO_ALLOWED_HOSTS` | your domain (comma-separated) or `*` | accept the public Host header on `/mcp` and `/api`; unset means localhost only |
| `IFGO_SCENARIO` | `empty` | judges start with no trips |
| `IFGO_DB` | `/data/ifgo.db` | database path; seeded once, never wiped on restart |
| `IFGO_SMTP_HOST` … `IFGO_SMTP_FROM` | optional | send `email_confirmation` over SMTP (STARTTLS, port 587) |

MCP is served stateless at `https://your.domain/mcp` (Streamable HTTP, no login), so a restart doesn't break a connected assistant. `GET /healthz` is the liveness probe.

> [!NOTE]
> **MCP config file.** Once deployed, run `python scripts/make_mcp_config.py <your.domain>`. It connects to the live `/mcp`, checks the required tools are listed and that `get_status` and `reconcile` answer, and only then writes `mcp-config.json` in the repo root:
> ```json
> {"mcpServers": {"ifgo": {"type": "http", "url": "https://<your.domain>/mcp"}}}
> ```
> [`deploy/mcp-config.json`](deploy/mcp-config.json) is the template; [`deploy/README.md`](deploy/README.md) has the steps.

> [!WARNING]
> Use an always-on host. A free tier that sleeps adds a cold start to the first call, which is long enough for a voice assistant to give up.

## Tests

| Layer | Checks |
|---|---|
| Engine and group tests | verdicts, budget, conflicts, ledger maths |
| Spec tests (`test_spec_codex.py`) | the hackathon guideline, point by point |
| MCP layer (`test_mcp_layer.py`) | the real server over stdio: tools described, plain errors, audit log written |
| Review fixes (`test_review_fixes.py`) | one test per issue found in independent review rounds |
| Black-box (`tests/blackbox`) | the judge flow over Streamable HTTP with a public Host header |
| `scripts/fuzz_errors.py` | 200+ bad inputs, plain errors, no crashes |
| `scripts/rehearsal.py` | the finale script, timed, with a transcript |

## Layout

```
ifgo/engine.py    commitments, decision engine, slots, compare, update_trip, summary (no MCP dependency)
ifgo/group.py     travellers, merged preferences, cost split, confirmation emails
ifgo/server.py    MCP server: typed tools, voice-first instructions, plain errors, audit log
ifgo/web.py       Streamable HTTP /mcp + JSON /api + UI, host allow-list, $PORT
ifgo/db.py        SQLite schema, connection, in-place migration
ifgo/market.py    deterministic simulated market for any city
ifgo/seed.py      scenarios: empty (hosted) and student_demo
frontend/         React 19 + Vite dashboard
demo.py           scripted conditional-trips run as an MCP client
scripts/          rehearsal.py, fuzz_errors.py, make_mcp_config.py
tests/            unit, spec, MCP layer, review fixes, blackbox (live)
deploy/           MCP config template and deploy notes
docs/             SYSTEM_DESIGN.md
```

## Roadmap

| | |
|:---:|---|
| ✅ | Conditional trips, decision engine, consent flow, ledger, group travel, audit log |
| 🔜 | Live airline and hotel data (Duffel) |
| 🔜 | Payments in test mode (Razorpay or Cashfree) |
| 🔜 | Multi-user login; money stored as integer paise |

Architecture, data model, decision algorithm and failure modes are in [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md).

## Team

Team hexShadows, SEED Hackathon 2026.
