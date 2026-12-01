# IF/GO: System Design

**SEED Hackathon 2026 · Team hexShadows** · Version 0.1 (prototype)

## 1. Overview

IF/GO is a conditional travel commitment system. The traveller tells an AI assistant which trips
they *might* take and what each one depends on (a selection, an approval, an acceptance). An
autonomous agent then manages the whole **portfolio** of possible trips. It decides when to commit
money, when to wait and when to back out, and it carries out bookings, changes and cancellations
through the **Model Context Protocol (MCP)**. The traveller never opens an app (the "No Screens"
sub-theme).

### 1.1 Goals

| # | Goal | How the design meets it |
|---|---|---|
| G1 | Model trips that depend on uncertain events | `trips.condition_event` → `events` with status and likelihood |
| G2 | Recommend book / hold / wait / skip / cancel, and explain why | Rule-based decision engine; every verdict carries reasons, stored in `decisions` |
| G3 | Handle conflicts and a shared budget across trips | Pairwise overlap detection; budget reserved in priority order |
| G4 | Let any MCP assistant operate the system without a UI | 18 typed MCP tools, plus server instructions, a resource and a prompt |
| G5 | Never move money without the traveller's consent | Two-step request → approve tokens |
| G6 | Every reported success is real and auditable | Atomic transactions, read-back verification, append-only ledger, reconciliation |

### 1.2 Non-goals (prototype scope)

- Real payment or provider integrations: all inventory is simulated and no real money moves.
- Multi-user accounts and authentication: one traveller per database.
- Automatic polling of external sources for event outcomes: events are set through `set_event_status`, as in the abstract's "simulated confirmation events".

## 2. Architecture

```mermaid
flowchart LR
    U([Traveller<br/>voice / chat]) <--> A[MCP assistant<br/>Claude Desktop / Claude Code / any MCP client]
    A <-- "MCP: stdio or streamable HTTP" --> S

    subgraph S[IF/GO MCP server · ifgo/server.py]
        T[Typed tool layer<br/>+ thread lock + error mapping]
    end

    subgraph E[Core engine · ifgo/engine.py]
        C1[1 · Conditional<br/>Commitment Engine]
        C2[2 · Multi-Scenario<br/>Decision Engine]
        C3[3 · Authorised<br/>Execution + Verification]
        C4[4 · Ledger &<br/>Reconciliation]
    end

    T --> C1 & C2 & C3 & C4
    C1 & C2 & C3 & C4 --> DB[(SQLite<br/>ifgo/db.py)]
    SEED[Simulated providers<br/>ifgo/seed.py] --> DB
```

**Layering rule:** `engine.py` has no MCP dependency. Every function takes a `sqlite3.Connection`
and returns plain dicts. The server is a thin adapter. This keeps the logic unit-testable
(`tests/`) and lets the same engine sit behind any interface (MCP, CLI, voice, HTTP).

| Module | Responsibility |
|---|---|
| `ifgo/db.py` | Schema (idempotent `CREATE IF NOT EXISTS`), connection factory, row helpers |
| `ifgo/engine.py` | All domain logic: conditions, packages, decisions, execution, ledger |
| `ifgo/server.py` | MCP tool definitions, assistant instructions, transport selection |
| `ifgo/seed.py` | Simulated inventory and the demo scenario |
| `demo.py` | Reference MCP client: launches the server over stdio and plays the assistant |

## 3. Data model

```mermaid
erDiagram
    EVENTS ||--o{ TRIPS : "gates"
    TRIPS ||--o{ BOOKINGS : "has"
    INVENTORY ||--o{ BOOKINGS : "reserved as"
    TRIPS ||--o{ LEDGER : "money for"
    BOOKINGS ||--o{ LEDGER : "entries"
    TRIPS ||--o{ DECISIONS : "explained by"

    EVENTS { text key PK; text status "pending|confirmed|rejected"; real likelihood }
    TRIPS { text id PK; text origin; text destination; date start_date; date end_date; real budget_cap; int priority "1-5"; text condition_event FK; text status }
    INVENTORY { text id PK; text kind "flight|train|hotel"; real price; int seats; bool refundable; real cancel_fee_pct; real price_trend }
    BOOKINGS { text id PK; text trip_id FK; text inventory_id FK; real price_paid; text status "confirmed|cancelled|replaced"; real refund; real fee }
    LEDGER { int id PK; text entry_type "charge|refund|fee"; real amount; text note }
    AUTHORIZATIONS { text token PK; text action "book|cancel|modify"; json payload; text status }
    DECISIONS { int id PK; text trip_id; text verdict; json reasons }
    SETTINGS { text key PK; text value "total_budget" }
```

### 3.1 Trip lifecycle

```mermaid
stateDiagram-v2
    [*] --> waiting: created with a pending condition
    [*] --> eligible: unconditional / condition already confirmed
    waiting --> eligible: event confirmed
    eligible --> waiting: event reset to pending
    waiting --> dropped: event rejected
    waiting --> booked: approved hold (refundable)
    eligible --> booked: approved booking
    booked --> cancelled: approved whole-trip cancellation
    booked --> waiting: last booking cancelled individually (then re-derived)
    dropped --> [*]
    cancelled --> [*]
```

Booked trips are never changed automatically when their event is rejected. The engine returns
`CANCEL_RECOMMENDED`, and the traveller has to approve the cancellation.

### 3.2 Ledger convention

Amounts are positive for money going out and negative for money coming back. A cancellation
writes a full `refund` reversal (−price) plus a separate `fee` entry (+fee), so fees are always
visible on their own line. The invariant checked after every write is:

```
SUM(ledger.amount) == SUM(price_paid of confirmed bookings) + SUM(fee of cancelled/replaced bookings)
```

## 4. Component design

### 4.1 Conditional Commitment Engine

- `create_trip` validates dates and priority, creates the condition event automatically if it doesn't exist yet,
  and sets the initial status from the event.
- `set_event_status` records the news, re-runs `evaluate_portfolio`, and returns the new verdicts plus a
  `status_changes` diff (for example, `T-BLR: waiting → eligible`), so the assistant can tell the traveller what changed.
- `_refresh_statuses` derives `waiting / eligible / dropped` from event state for unbooked trips only.

### 4.2 Multi-Scenario Decision Engine

**Packages.** For each trip, the engine builds two candidate itineraries from inventory with seats available:
`cheapest`, and `flexible` (every item refundable). Each itinerary is outbound (departing on the start date or the
day before) + return (on the end date) + hotel (covering the stay, if `needs_hotel`). Each package exposes total
cost, cancellation cost and expected price rise.

**Two-pass portfolio evaluation** (trips sorted by priority descending, then start date):

```mermaid
flowchart TD
    P1[Pass 1: booked trips] --> R{condition rejected OR<br/>higher-priority overlapping trip<br/>eligible/booked?}
    R -- yes --> CR[CANCEL_RECOMMENDED<br/>add refund estimate to 'freed']
    R -- no --> K[KEEP]
    CR & K --> P2[Pass 2: unbooked trips, priority order]
    P2 --> S{higher-priority overlapping<br/>trip eligible/booked?}
    S -- yes --> SK[SKIP_CONFLICT]
    S -- no --> AV{itinerary available?}
    AV -- no --> NA[NO_AVAILABILITY]
    AV -- yes --> B{cheapest ≤ min&#40;cap, remaining − reserved + freed&#41;?}
    B -- no --> OB[OVER_BUDGET]
    B -- yes --> EL{eligible?}
    EL -- yes --> BN[BOOK_NOW<br/>flexible package if a stronger<br/>overlapping trip is still pending]
    EL -- no, pending --> SP{stronger overlapping<br/>trip pending?}
    SP -- yes --> W1[WAIT]
    SP -- no --> EV{expected loss:<br/>hold &lt; wait?}
    EV -- yes --> HR[HOLD_REFUNDABLE]
    EV -- no --> W2[WAIT]
```

**Expected-loss rule for pending trips** (with *p* = the traveller's likelihood estimate):

```
loss_hold = (1 − p) · cancellation_cost(flexible) + p · (flexible.total − cheapest.total)
loss_wait = p · expected_price_rise(cheapest)      × 1.25 if any item has ≤ 4 seats left
```

**Budget reservation.** As pass 2 goes through trips in priority order, every `BOOK_NOW` or `HOLD_REFUNDABLE`
package is added to `reserved`, so a lower-priority trip can never use money a higher-priority trip needs.
Refunds from `CANCEL_RECOMMENDED` (pass 1) are added back as `freed`. Without this, the demo's Pune trip
would show `OVER_BUDGET` just because the Bangalore money hadn't been refunded yet.

The rules are deterministic and every verdict comes with its reasons, which makes them explainable
(see the abstract's "Expected Outcomes"). Each evaluation writes its reasons to `decisions`, and
`explain_trip` returns that history.

### 4.3 Authorised Execution

```mermaid
sequenceDiagram
    actor T as Traveller
    participant A as MCP assistant
    participant S as IF/GO server
    participant D as SQLite

    T->>A: "Book the Mumbai trip"
    A->>S: request_booking(trip_id)
    S->>D: INSERT authorizations (pending, payload, summary)
    S-->>A: token + summary (items, total, warnings)
    A->>T: reads summary, asks for consent
    T->>A: "Yes"
    A->>S: approve_action(token)
    S->>D: BEGIN IMMEDIATE
    S->>D: check seats · decrement · INSERT bookings · INSERT ledger · trip→booked · auth→approved
    S->>D: COMMIT (or ROLLBACK on any error)
    S->>D: read back bookings + reconcile ledger
    S-->>A: result=SUCCESS | FAILED_VERIFICATION, bookings, budget
    A->>T: "Done and verified"
```

- **Request tools** (`request_booking`, `request_cancellation`, `request_modification`) are read-only apart from
  writing the authorization row. Their summaries include the totals, which fares are non-refundable, budget
  warnings and pending-condition warnings.
- **Approval** works only for `pending` tokens, and each token can be used once. `reject_action` discards one.
- **Modification** works as cancel-old (`replaced`, fee applied) plus book-new, inside the same transaction.
  The quoted net cost is `new.price − (old.price_paid − fee)`.
- **Read-back verification** (`_verify`) confirms that every affected booking has the expected status and inventory,
  and that the ledger reconciles. Only then does the assistant get `SUCCESS`.

### 4.4 MCP interface

| Area | Tools |
|---|---|
| Portfolio | `get_status`, `create_trip`, `set_event_status`, `update_event_likelihood`, `set_total_budget`, `evaluate_portfolio`, `detect_conflicts`, `explain_trip` |
| Inventory | `search_inventory` |
| Execution | `request_booking`, `request_cancellation`, `request_modification`, `approve_action`, `reject_action`, `list_pending_approvals` |
| Finance | `get_ledger`, `reconcile` |
| Demo | `reset_demo`; resource `ifgo://status`; prompt `plan_my_travel` |

Tool argument types (including `Literal` enums for status, kind and package) become JSON Schema, so the assistant
gets typed contracts. The server's `instructions` describe the workflow and the rule "never approve on your own"
for the assistant. Domain errors (`IfGoError`) come back as `{"error": "..."}` instead of protocol failures, so
the assistant can recover in conversation. Natural-language parsing is left to the assistant: it turns
"only if I'm selected" into `create_trip(..., condition_event=...)`.

## 5. Cross-cutting concerns

| Concern | Approach |
|---|---|
| **Consistency** | Each approved action runs as one `BEGIN IMMEDIATE … COMMIT`. Any exception rolls back, so nothing is half-charged. Seats are re-checked inside the transaction (handling a sell-out between request and approval). |
| **Concurrency** | The MCP SDK runs sync tools on worker threads. The single connection is opened with `check_same_thread=False`, and every tool call is serialized with a process-wide lock. |
| **Safety** | Consent is enforced in two places: the protocol needs a token, and the assistant instructions forbid self-approval. Tokens are random (`AUTH-` + 6 hex characters) and single-use. |
| **Auditability** | Append-only ledger, a decision log with reasons, an authorization history and per-trip spend vs. cap in `reconcile`. |
| **Explainability** | Every verdict includes the numbers behind it (limits, expected losses, refund estimates). |
| **Configuration** | `IFGO_DB` sets the database path; `--http` selects streamable HTTP on `:8000/mcp`. stdio is the default. |
| **Testing** | 11 pytest cases cover planning, consent, single-use tokens, event transitions, conflict reconsideration, modification, budget, new conditions and rollback. `demo.py` runs the whole flow over real MCP stdio. |

## 6. Failure modes

| Failure | Behaviour |
|---|---|
| Item sells out after request, before approval | Transaction rolls back; error returned; no charge, no booking |
| Approve an already-used or rejected token | `IfGoError` ("request the action again") |
| Booked trip's condition rejected | `CANCEL_RECOMMENDED` with refund/fee estimate; nothing changes until approved |
| Ledger/bookings mismatch after a write | `result=FAILED_VERIFICATION` with a list of problems; the assistant must not claim success |
| No complete itinerary | `NO_AVAILABILITY` verdict |
| Bad ids / invalid input | `{"error": ...}` returned to the assistant |

## 7. Path to production

| Area | Prototype | Production |
|---|---|---|
| Providers | Seeded SQLite inventory | Provider adapters (GDS / airline / rail / hotel APIs) behind the same `search` / `book` / `cancel` interface |
| Events | `set_event_status` tool | Connectors (email, calendar, portal webhooks) that set event status, with traveller confirmation |
| Storage | SQLite, single user | Postgres with per-user tenancy and row-level security |
| Auth | Local, trusted client | MCP OAuth (`auth` support in the SDK), plus per-user tokens bound to approvals |
| Optimizer | Greedy priority rules | Constraint solver (e.g. OR-Tools CP-SAT) over every combination of trips, fares and conditions |
| Pricing | Static `price_trend` | Learned fare forecasts and live seat counts |
| Approvals | Token in conversation | Out-of-band confirmation (push/OTP) for amounts above a threshold, plus expiry |

## 8. Demo scenario (reference)

₹30,000 budget. Mumbai interview (priority 5, confirmed), Pune conference (priority 4, paper 40%), Bangalore
hackathon (priority 3, selection 60%). Pune and Bangalore overlap.

1. Mumbai `BOOK_NOW`; Pune and Bangalore `WAIT` → Mumbai booked (₹9,400).
2. Hackathon confirmed → Bangalore `eligible`, `BOOK_NOW` on the refundable package (₹15,200) because Pune is still pending.
3. Paper accepted → Bangalore `CANCEL_RECOMMENDED` (refund ₹12,960, fee ₹2,240) → Pune `BOOK_NOW` (₹15,300) using the freed money.
4. Mumbai return train → flight modification (fee ₹290, net ₹2,490).
5. Reconcile: active ₹26,900 + fees ₹2,530 = ledger ₹29,430, balanced.
