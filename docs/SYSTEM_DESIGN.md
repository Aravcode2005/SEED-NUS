# IF/GO: System Design

**SEED Hackathon 2026 · Team hexShadows** · Version 0.3.1 (hackathon submission, review-hardened)

> **Status legend:** ✅ **Built** (in the code and tested) · 🔜 **Planned** (designed, not built yet).
> Anything marked 🔜 must not be presented as working.

**What changed since v0.1**
- ✅ Double-booking fix: a trip can't be booked twice, and approval tokens are checked inside the transaction (§4.3).
- ✅ REST API (`ifgo/web.py`) and React web dashboard (`frontend/`), so there are "two front doors, one brain" (§2).
- ✅ Tests: 14 engine tests + 8 web API tests = 22 (§5).
- 🔜 Real data through **Duffel** (flights + Stays hotels) behind a provider layer (§4.5).
- 🔜 **Integer paise** money, real fare rules, price history (§3.3).
- 🔜 **Razorpay/Cashfree payments in test mode**: approval = traveller pays with UPI PIN/OTP (§4.6).
- ✅ Audit log of every AI tool call (`audit_log`, written in `server._wrap`).
- 🔜 Multiple users, token expiry (§4.7, §7).

## 1. Overview

IF/GO is a conditional travel commitment system. The traveller tells an AI assistant which trips
they *might* take and what each one depends on (a selection, an approval, an acceptance). An
autonomous agent then manages the whole **portfolio** of possible trips. It decides when to commit
money, when to wait and when to back out, and it carries out bookings, changes and cancellations
through the **Model Context Protocol (MCP)**. The traveller never has to open an app (the "No Screens"
sub-theme); a web dashboard exists for viewing and approving.

**One line:** *IF/GO is an AI travel agent that plans trips which might happen, works out the risk,
and books, cancels and refunds through Claude, with the human approving every payment.*

### 1.1 Goals

| # | Goal | How the design meets it | Status |
|---|---|---|---|
| G1 | Model trips that depend on uncertain events | `trips.condition_event` → `events` with status and likelihood | ✅ |
| G2 | Recommend book / hold / wait / skip / cancel, and explain why | Rule-based decision engine; every verdict carries reasons, stored in `decisions` | ✅ |
| G3 | Handle conflicts and a shared budget across trips | Pairwise overlap detection; budget reserved in priority order | ✅ |
| G4 | Let any MCP assistant operate the system without a UI | 18 typed MCP tools, plus server instructions, a resource and a prompt | ✅ |
| G5 | Never move money without the traveller's consent | Two-step request → approve tokens; later, payment with UPI PIN/OTP | ✅ / 🔜 |
| G6 | Every reported success is real and auditable | Atomic transactions, read-back verification, append-only ledger, reconciliation | ✅ |
| G7 | A trip is never booked or charged twice | Duplicate check + token check inside `BEGIN IMMEDIATE`; later, idempotency keys on payments | ✅ / 🔜 |
| G8 | Use real flights and hotels | Provider layer with `DuffelProvider` (test mode first, then live) and `MockProvider` | 🔜 |
| G9 | Risk decisions use real fare rules | Refundable/penalty/deadline from the provider; trends from `price_history` | 🔜 |
| G10 | Many travellers, each with their own Claude | `users` table, per-user API key, isolation tests | 🔜 |

### 1.2 Non-goals (current scope)

- **Real money.** Payments stay in the gateway's **test mode** until business registration, gateway KYC and tax/travel rules are sorted (with professional advice).
- **Direct airline/hotel contracts.** We rent supply from Duffel instead of IATA accreditation or GDS/NDC contracts.
- **Automatic detection of event outcomes** (reading email, portals). Events are set through `set_event_status` when the traveller reports news.

### 1.3 What is real vs simulated (honesty table)

| Part | Today | After the roadmap |
|---|---|---|
| Flights/hotels | Simulated (`seed.py`: Delhi ↔ Mumbai/Bangalore/Pune) | Duffel. **Test mode returns a sandbox airline ("Duffel Airways") with fake prices;** real prices need a verified live account |
| Fare rules, price trends | Made-up numbers in `seed.py` | From Duffel offer conditions and our own `price_history` |
| Payment | None (approval token only) | Razorpay/Cashfree **test mode** (test UPI/cards, no real money) |
| Decision engine, ledger, consent flow | Real logic | Same logic, fed with real data |

## 2. Architecture

**Style: hexagonal (ports and adapters).** The engine in the middle knows nothing about MCP, HTTP,
Duffel or Razorpay. *Input adapters* (MCP, REST) call the engine; *output adapters* (providers,
payment gateway) are called by it through small interfaces.

```mermaid
flowchart LR
    U([Traveller<br/>voice / chat]) <--> A[MCP assistant<br/>Claude Desktop / Claude Code / any MCP client]
    B([Traveller<br/>browser]) <--> F[React dashboard<br/>frontend/ ✅]

    A <-- "MCP: stdio or streamable HTTP /mcp" --> S
    F <-- "REST JSON /api/*" --> W

    subgraph IN[Input adapters]
        S[MCP server · server.py ✅]
        W[REST API · web.py ✅]
    end

    subgraph E[Core engine · engine.py]
        C1[1 · Conditional<br/>Commitment Engine]
        C2[2 · Multi-Scenario<br/>Decision Engine]
        C3[3 · Authorised<br/>Execution + Verification]
        C4[4 · Ledger &<br/>Reconciliation]
    end

    S & W --> E
    E --> DB[(SQLite · db.py)]

    subgraph OUT[Output adapters 🔜]
        P[TravelProvider interface]
        P --> MP[MockProvider<br/>tests + fast-forward demo]
        P --> DP[DuffelProvider<br/>flights + Stays]
        G[PaymentGateway interface]
        G --> RZ[Razorpay / Cashfree<br/>test mode]
    end

    E --> P
    E --> G
    RZ -- "webhooks (signed)" --> W
    SEED[seed.py<br/>simulated inventory ✅] --> DB
```

**Layering rules**
1. `engine.py` has no MCP, HTTP or vendor dependency. Every function takes a `sqlite3.Connection` and returns plain dicts.
2. `server.py` and `web.py` are thin: every route/tool maps to one engine function. They share one DB connection and one lock (same process).
3. **Never call an external API (Duffel, gateway) while holding the lock or inside `BEGIN IMMEDIATE`.** Network calls are slow and can hang; holding the lock would freeze every other request. Pattern: call the API first, then open a short transaction to record the result. 🔜
4. Secrets (Duffel token, gateway keys) are read from `.env`, which is git-ignored. Never in code.

| Module | Responsibility | Status |
|---|---|---|
| `ifgo/db.py` | Schema (idempotent `CREATE IF NOT EXISTS`), connection factory, row helpers | ✅ |
| `ifgo/engine.py` | All domain logic: conditions, packages, decisions, execution, ledger | ✅ |
| `ifgo/server.py` | MCP tool definitions, assistant instructions, transport selection | ✅ |
| `ifgo/web.py` | REST adapter over the engine; serves the built frontend; mounts MCP at `/mcp` | ✅ |
| `frontend/` | React 19 + TypeScript + Vite dashboard (trips, timeline, decisions, money, approvals) | ✅ |
| `ifgo/seed.py` | Simulated inventory and the demo scenario | ✅ |
| `ifgo/providers/` | `TravelProvider` interface, `Offer` shape, `MockProvider`, `DuffelProvider` | 🔜 |
| `ifgo/payments/` | `PaymentGateway` interface, Razorpay/Cashfree adapter, webhook verification | 🔜 |
| `demo.py` | Reference MCP client: launches the server over stdio and plays the assistant | ✅ |

### 2.1 Web adapter security ✅

- **Host check:** requests must come to `localhost` (stops DNS-rebinding attacks from other websites).
- **JSON-only POSTs:** state-changing requests must be `application/json` (a basic CSRF guard; plain HTML forms can't send it).
- **Viewing never writes:** `GET /api/plan` calls `evaluate_portfolio(log=False)`, so refreshing the page doesn't fill the decision log.

## 3. Data model

### 3.1 Current schema ✅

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
    AUTHORIZATIONS { text token PK; text action "book|cancel|modify"; json payload; text status "pending|approved|rejected|expired" }
    DECISIONS { int id PK; text trip_id; text verdict; json reasons }
    SETTINGS { text key PK; text value "total_budget" }
```

### 3.2 Trip lifecycle ✅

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

### 3.3 Planned schema changes 🔜

| Change | Why |
|---|---|
| **All money columns → `INTEGER` paise** (`price`, `price_paid`, `refund`, `fee`, `amount`, `budget_cap`, budget) | Floats can't store most decimals exactly (`0.1 + 0.2 ≠ 0.3`). Gateways and accounting use the smallest unit. ₹9,400.50 = `940050` |
| **`inventory` → `offers`**: add `provider` (`mock`/`duffel`), `external_id`, `currency`, `expires_at`, `fetched_at` | Duffel offers expire within minutes; we must know where an offer came from and whether it's still valid |
| **Fare rules on offers**: `refundable`, `cancel_penalty_paise`, `change_allowed`, `change_penalty_paise`, `cancel_deadline` | Risk maths needs real refund rules instead of a made-up `cancel_fee_pct` |
| **`bookings`**: add `provider`, `external_order_id` | Link our booking to the Duffel order, to cancel it later and to reconcile |
| **`price_history`** (`route`, `travel_date`, `price_paise`, `observed_at`) | Measure price trends from our own observations instead of `price_trend` from `seed.py` |
| **`payments`** (`id`, `auth_token` FK, `gateway`, `gateway_order_id`, `gateway_payment_id`, `amount_paise`, `status` `created→authorised→captured / voided / refunded`, `idempotency_key` UNIQUE) | Track money with the gateway and stop double-processing |
| **`webhook_events`** (`event_id` UNIQUE, `received_at`, `payload`) | Gateways retry webhooks; a UNIQUE event id means we process each one once |
| **`authorizations.expires_at`** | Old tokens stop working (prices change; stale consent is not consent) |
| **`users`** (`id`, `api_key_hash`, `budget_paise`) + `user_id` on trips, events, bookings, ledger, authorizations, payments | Many travellers; every query filtered by user |
| **IDs from random/UUID, not `COUNT(*)+1`** | `COUNT(*)+1` can collide (two inserts, or after deletes) |
| **`audit_log`** (`ts`, `user_id`, `tool`, `args`, `result`) | Replay exactly what the AI did |

### 3.4 Ledger convention ✅

Amounts are positive for money going out and negative for money coming back. A cancellation
writes a full `refund` reversal (−price) plus a separate `fee` entry (+fee), so fees are always
visible on their own line. The invariant checked after every write is:

```
SUM(ledger.amount) == SUM(price_paid of confirmed bookings) + SUM(fee of cancelled/replaced bookings)
```

**Important limit:** this checks **consistency** (do the tables agree?), not **correctness** (should this
booking exist?). The v0.1 double-booking bug passed reconciliation because both tables were wrong
together. Correctness is protected by the checks in §4.3. With payments, reconciliation becomes
**three-way**: IF/GO ledger ↔ gateway ↔ Duffel orders. 🔜

## 4. Component design

### 4.1 Conditional Commitment Engine ✅

- `create_trip` validates dates and priority, creates the condition event automatically if it doesn't exist yet,
  and sets the initial status from the event.
- `set_event_status` records the news, re-runs `evaluate_portfolio`, and returns the new verdicts plus a
  `status_changes` diff (for example, `T-BLR: waiting → eligible`), so the assistant can tell the traveller what changed.
- `_refresh_statuses` derives `waiting / eligible / dropped` from event state for unbooked trips only.

### 4.2 Multi-Scenario Decision Engine ✅ (v2 🔜)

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
Refunds from `CANCEL_RECOMMENDED` (pass 1) are added back as `freed`.

**Risk engine v2** 🔜 keeps the same verdicts and two passes, but feeds them real numbers:

```
Cost of booking a NON-refundable fare now = (1 − p) × full price
Cost of holding a REFUNDABLE fare now     = (1 − p) × real cancel penalty + p × refundable premium
Cost of WAITING                           = p × expected rise (from price_history) + scarcity risk (real seats)
```

- Penalties and deadlines come from the provider's fare rules, not `cancel_fee_pct`.
- **Deadline watcher:** "cancel before 8 March or lose ₹6,000" becomes part of the verdict and its reasons.
- **Non-refundable warning:** while a trip is still uncertain, the engine avoids non-refundable fares and says so clearly.

### 4.3 Authorised Execution ✅ (updated in v0.2)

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
    S->>D: token still pending? · trip not already booked? · seats left?
    S->>D: decrement seats · INSERT bookings · INSERT ledger · trip→booked · auth→approved
    S->>D: COMMIT (or ROLLBACK on any error, then auth→rejected if it was pending)
    S->>D: read back bookings + reconcile ledger
    S-->>A: result=SUCCESS | FAILED_VERIFICATION, bookings, budget
    A->>T: "Done and verified"
```

- **Request tools** (`request_booking`, `request_cancellation`, `request_modification`) are read-only apart from
  writing the authorization row. Their summaries include the totals, which fares are non-refundable, budget
  warnings and pending-condition warnings.
- **Approval** works only for `pending` tokens, and each token can be used once. `reject_action` discards one.
- **v0.2 fix: no double booking** ✅
  - `_execute_book` refuses if the trip already has confirmed bookings ("already booked; nothing was charged").
  - The "is this token still pending?" check now runs **inside** `BEGIN IMMEDIATE`, so two approvals arriving at the
    same moment take turns. The second one sees the first one's result.
  - If an approval fails, the transaction rolls back, and the token is marked `rejected` (only if it was still
    `pending`), so it disappears from the pending list. An already approved token stays `approved`.
- **Modification** works as cancel-old (`replaced`, fee applied) plus book-new, inside the same transaction.
  The quoted net cost is `new.price − (old.price_paid − fee)`.
- **Read-back verification** (`_verify`) confirms that every affected booking has the expected status and inventory,
  and that the ledger reconciles. Only then does the assistant get `SUCCESS`.
- 🔜 **Token expiry** (`expires_at`) and **re-quote at approval**: if the provider's price changed since the request,
  the traveller must approve the new price.

### 4.4 MCP interface ✅ (additions 🔜)

| Area | Tools |
|---|---|
| Portfolio | `get_status`, `create_trip`, `set_event_status`, `update_event_likelihood`, `set_total_budget`, `evaluate_portfolio`, `detect_conflicts`, `explain_trip` |
| Inventory | `search_inventory` · 🔜 `search_flights`, `search_hotels` (via provider) |
| Execution | `request_booking`, `request_cancellation`, `request_modification`, `approve_action`, `reject_action`, `list_pending_approvals` |
| Finance | `get_ledger`, `reconcile` |
| Demo | `reset_demo`; resource `ifgo://status`; prompt `plan_my_travel` |

Tool argument types (including `Literal` enums for status, kind and package) become JSON Schema, so the assistant
gets typed contracts. Domain errors (`IfGoError`) come back as `{"error": "..."}` instead of protocol failures, so
the assistant can recover in conversation.

**Autonomy policy: what Claude may do alone**

| Action | Claude alone? |
|---|---|
| Search, compare, explain, recommend | ✅ Yes |
| Record news ("I got selected") when the traveller says it | ✅ Yes |
| Prepare a booking, cancellation or change (quote + token) | ✅ Yes, nothing is charged |
| **Pay** | ❌ Never. Human UPI PIN or OTP (🔜 with payments) |
| **Cancel or change** an existing booking | ❌ Needs human approval, with refund and fees shown first |

Today `approve_action` is an MCP tool, so consent is enforced by the protocol plus the assistant instructions.
With payments, consent is enforced by **bank security**: Claude doesn't have the traveller's UPI PIN.

### 4.5 Provider layer 🔜

**Why:** we can't get airline/hotel data directly (that needs IATA accreditation, GDS/NDC contracts and financial
guarantees), so we rent it from **Duffel** (flights + Stays). Amadeus Self-Service is shut down, so we avoid it.
**SerpApi** is a backup for live flight *prices* only (search, no booking).

**One shape, many sources.** The engine only ever sees an `Offer`. Each provider translates its own format into it.

```python
@dataclass
class Offer:
    provider: str            # "mock" | "duffel"
    external_id: str         # Duffel offer id, e.g. "off_..."
    kind: str                # "flight" | "hotel"
    origin: str | None
    destination: str
    depart_date: str
    arrive_date: str | None
    price_paise: int
    currency: str
    refundable: bool
    cancel_penalty_paise: int | None
    change_allowed: bool
    cancel_deadline: str | None
    seats: int | None
    expires_at: str | None

class TravelProvider(Protocol):
    def search(self, query: SearchQuery) -> list[Offer]: ...
    def book(self, offer: Offer, travellers: list[Traveller]) -> ProviderBooking: ...
    def quote_cancel(self, booking_ref: str) -> CancelQuote: ...
    def cancel(self, booking_ref: str) -> CancelResult: ...
```

| Provider | Used for |
|---|---|
| `MockProvider` | Offline tests, and the "fast-forward" demo (deterministic, no network) |
| `DuffelProvider` (test token `duffel_test_…`) | Development: real API calls, sandbox airline, fake prices |
| `DuffelProvider` (live token) | Real prices, after Duffel verifies the account |

**Supporting pieces:** place → airport lookup (Switzerland → ZRH/GVA/BSL), timeouts, retries with backoff,
short caching of searches, and a **live ↔ mock switch** as the demo fallback.

### 4.6 Payments 🔜 (test mode only)

There are **two money movements**: the traveller pays IF/GO (payment gateway), and IF/GO pays the supplier
(Duffel balance). The ledger tracks both.

**Order of steps: authorise → book → capture** (a saga: every step has an undo).

```mermaid
sequenceDiagram
    actor T as Traveller
    participant I as IF/GO
    participant G as Gateway (test mode)
    participant D as Duffel

    I->>G: create order (amount in paise, idempotency key)
    I-->>T: checkout link
    T->>G: pays with UPI PIN / OTP
    G->>I: webhook "authorised" (HMAC signed)
    I->>I: verify signature · dedupe event_id · payment→authorised
    I->>D: book offer (outside any DB lock)
    alt booking succeeds
        I->>G: capture
        I->>I: BEGIN · bookings + ledger charge + payment→captured · COMMIT
    else booking fails
        I->>G: void (traveller never charged)
        I->>I: payment→voided · token→rejected
    end
```

**Five rules**

| Rule | Why |
|---|---|
| Use the gateway's **hosted checkout**; never touch card numbers | Keeps our servers out of PCI DSS scope |
| **Never trust the browser** saying "paid" | Anyone can fake a redirect; confirm server-to-server |
| **Verify webhook signatures** (HMAC) | Otherwise anyone could post a fake "paid" message |
| **Idempotency everywhere** | Gateways retry; process each event once (`webhook_events.event_id` UNIQUE) |
| **Integer paise only** | Matches the gateway's units; no rounding errors |

**Cancellation → refund** follows the fare rules: full, partial (minus penalty) or none, with refund and fee as
separate ledger lines (the existing convention). A background job finds **stuck payments** (authorised but never
captured or voided) and resolves them.

### 4.7 Multiple users 🔜

- `users` table; `user_id` on every owned row; every query filtered by user.
- Each traveller connects their own Claude with a personal API key (`Authorization: Bearer …` header on MCP over HTTP);
  website login for the dashboard. Keys stored hashed.
- **Isolation test:** user A can never read or change user B's data.

## 5. Cross-cutting concerns

| Concern | Approach | Status |
|---|---|---|
| **Consistency** | Each approved action runs as one `BEGIN IMMEDIATE … COMMIT`. Any exception rolls back, so nothing is half-charged. Seats, token status and existing bookings are re-checked inside the transaction | ✅ |
| **Concurrency** | Within one process, every tool/route is serialized by a process-wide lock. Across processes, `BEGIN IMMEDIATE` makes writers take turns, which is why correctness checks live inside it | ✅ |
| **External calls** | Never inside a transaction or lock; timeouts and retries; results recorded in a short transaction afterwards | 🔜 |
| **Safety** | Consent needs a single-use token today; bank PIN/OTP with payments; autonomy policy (§4.4) | ✅ / 🔜 |
| **Secrets** | `.env` (git-ignored) for Duffel and gateway keys | 🔜 |
| **Auditability** | Append-only ledger, decision log with reasons, authorization history, per-trip spend vs cap, audit log of every AI tool call | ✅ |
| **Explainability** | Every verdict includes the numbers behind it | ✅ |
| **Configuration** | `IFGO_DB` sets the database path; `--http` selects streamable HTTP on `:8000/mcp`; stdio is the default. 🔜 `IFGO_PROVIDER=mock|duffel` | ✅ / 🔜 |
| **Testing** | 14 engine tests (planning, consent, single-use tokens, events, conflicts, modification, budget, rollback, **no double booking**, **losing token rejected**, **approved token stays approved**) + 8 REST API tests = **22**. `demo.py` runs the whole flow over real MCP stdio. Rule: no feature without a test, especially money | ✅ |

## 6. Failure modes

| Failure | Behaviour | Status |
|---|---|---|
| Item sells out after request, before approval | Transaction rolls back; error returned; no charge, no booking | ✅ |
| Two approvals for the same trip | Second one fails ("already booked; nothing was charged"); its token becomes `rejected` | ✅ |
| Same token approved twice (even at the same moment) | Second one fails; token stays `approved` | ✅ |
| Approve a rejected or unknown token | `IfGoError` ("request the action again") | ✅ |
| Booked trip's condition rejected | `CANCEL_RECOMMENDED` with refund/fee estimate; nothing changes until approved | ✅ |
| Ledger/bookings mismatch after a write | `result=FAILED_VERIFICATION` with a list of problems; the assistant must not claim success | ✅ |
| No complete itinerary | `NO_AVAILABILITY` verdict | ✅ |
| Bad ids / invalid input | `{"error": ...}` returned to the assistant | ✅ |
| Provider price changed since request | Re-quote; traveller approves the new price | 🔜 |
| Provider timeout / down | Retry with backoff; then clear error; demo can switch to mock | 🔜 |
| Payment authorised, booking fails | Void the payment; traveller never charged | 🔜 |
| Server crashes after booking, before capture | Stuck-payment job finds it and captures (booking exists) or voids/cancels | 🔜 |
| Duplicate webhook | Ignored by `webhook_events` UNIQUE event id | 🔜 |
| Fake webhook | Rejected by signature check | 🔜 |

## 7. Roadmap

Built feature by feature, each on its own branch, merged only when all tests pass (`main` must always demo).

| Stage | Phase | What | Status |
|---|---|---|---|
| — | 0 | Double-booking fix + token check inside transaction | ✅ |
| A | 1 | First Duffel API call (test token in `.env`) | 🔜 in progress |
| B | 1 | `Offer` shape, `TravelProvider`, `MockProvider`, `DuffelProvider` | 🔜 |
| C | 1 | Store offers with fare rules; **integer paise**; random IDs | 🔜 |
| D | 1–2 | Book and cancel through Duffel (test); re-quote at approval; live ↔ mock switch | 🔜 |
| E | 3 | Risk engine v2: real penalties, `price_history`, deadline watcher, smart cancellation | 🔜 |
| F | 5 | Payments in test mode: checkout, webhooks, authorise → book → capture, refunds, stuck-payment job; **token expiry** | 🔜 |
| G | 4, 6, 7 | Multiple users; per-user audit log; Claude search tools + UI search screen; live UI updates (polling → SSE); HTTPS deploy | 🔜 |
| Later | 8 | Real money (business registration, gateway KYC, tax/travel rules, with professional advice); Postgres; workers; OAuth | 🔜 |

**Hackathon minimum demo:** Phase 0 + Duffel search/book/cancel (test) + live prices if the account is verified
(otherwise clearly labelled sandbox) + risk on real fare rules + test-mode payment checkout.

## 8. Demo scenario (reference, simulated data) ✅

₹30,000 budget. Mumbai interview (priority 5, confirmed), Pune conference (priority 4, paper 40%), Bangalore
hackathon (priority 3, selection 60%). Pune and Bangalore overlap.

1. Mumbai `BOOK_NOW`; Pune and Bangalore `WAIT` → Mumbai booked (₹9,400).
2. Hackathon confirmed → Bangalore `eligible`, `BOOK_NOW` on the refundable package (₹15,200) because Pune is still pending.
3. Paper accepted → Bangalore `CANCEL_RECOMMENDED` (refund ₹12,960, fee ₹2,240) → Pune `BOOK_NOW` (₹15,300) using the freed money.
4. Mumbai return train → flight modification (fee ₹290, net ₹2,490).
5. Reconcile: active ₹26,900 + fees ₹2,530 = ledger ₹29,430, balanced.
---

## 9. Hackathon submission changes (v0.3) ✅

What changed for the No Screens finale ("plan, book, change twice, cancel, check the money, by voice"),
mapped to the IF/GO change plan.

| Change | Where | What it does |
|---|---|---|
| 1. Public MCP endpoint | `ifgo/web.py`, `Dockerfile` | `IFGO_ALLOWED_HOSTS` (domain list or `*`) feeds both the MCP transport security (no more 421) and the `/api` host check (no more 403); unset = localhost only. MCP is stateless. `$PORT` → bind `0.0.0.0`. `--quiet`. `/healthz`. |
| 2. Any-city market | `ifgo/market.py` | ~85 cities (code, coordinates, cost index, tags). Flights (4–5), trains (Indian routes < 1,500 km), stays (5 tiers), activities (6, by city tags). Seeded with `route|date|kind`, so ids and prices are stable; generates only where nothing exists, so demo routes are untouched. |
| 3. Schema + migration | `ifgo/db.py` | `inventory.kind` allows `activity` (table rebuilt when the old CHECK is found), `inventory.details` and `trips.preferences` JSON columns, `settings.budget_mode`. Idempotent, runs in `connect()`. |
| 4. Slot guard | `engine._check_slots` | One outbound, one return, one stay, each activity once, checked at request time and again inside the `BEGIN IMMEDIATE` approval transaction. Error keeps "already booked". Booked trips accept explicit items. Request summaries warn when a booking or change pushes the trip over its budget. |
| 5. Tools | `ifgo/server.py` | `search_flights`, `search_stays`, `search_activities`, `set_preferences`, `compare_options`, `book_item`, `change_booking`, `cancel_booking`, `update_trip`, `get_trip_summary`, `reset_demo_data` (replaces `reset_demo`). Argument errors are rewritten into one plain sentence; any unexpected exception becomes `{"error": ...}` and the transaction is rolled back. |
| 6. `update_trip` | `engine.update_trip` | Validates, saves, generates the new market, lists bookings that no longer fit with up to three cheapest replacements plus a `closest_match` (same hotel tier / nearest departure / same activity), never moves money. Auto budget follows `budget_cap`. |
| 7. Preferences + compare | `engine.set_preferences`, `engine.compare_options` | Hard filters (refundable_only, transport, min_hotel_rating) apply only when set. Score 0–100: price (√ of cheapest/price, so a much cheaper train does not drown a preference), refundability (heavier for conditional trips), time-of-day match (+25 / −15), rating, interests, scarcity, budget fit. Reasons are short phrases; the recommendation says why the top option beats the cheapest. |
| 8. Trip summary | `engine.trip_summary` | Headline to read out, day-by-day itinerary, missing slots, `charges − refunds + fees = net spent` vs the trip budget, past changes, global reconciliation, pending approvals. Budget `auto` mode: new trips add their cap to the overall budget. |
| 9. Scenarios + instructions | `ifgo/seed.py`, `INSTRUCTIONS` | `empty` (hosted default, `auto` budget) and `student_demo`. Seeding happens once per database, so a restart never wipes a judge's trips. Instructions are rewritten for short spoken turns. |

**Verification.** `pytest` runs the original tests, the spec tests (`test_spec_codex.py`, written independently
from the change plan) and the MCP-layer tests. `scripts/rehearsal.py` plays the finale over Streamable HTTP with a
public Host header and asserts each call stays under 1 s, with no errors, and that the final equation holds.
`scripts/fuzz_errors.py` sends 200+ bad inputs to every tool and checks the host rules. `tests/test_review_fixes.py` pins the review fixes (9.1).

### 9.1 Review hardening (v0.3.1) ✅

An independent three-part review (money and bookings; spec and rehearsal; robustness and deployment) found the
issues below. Each one is fixed and pinned by a test in `tests/test_review_fixes.py`.

| Issue | Fix |
|---|---|
| A quote approved after the trip changed charged for the old dates; a whole-trip cancel approved after a new booking left that booking paid | Book and modify quotes carry a trip fingerprint (cities, dates, hotel need); whole-trip cancels carry the booking set. Approval re-checks both inside the transaction and refuses stale quotes with nothing charged. Budget-only changes do not invalidate quotes. |
| A rejected condition still allowed new charges; a trip created against a rejected event started as `waiting` | New bookings and paid changes are refused once the condition is rejected (cancellation still works); such trips start as `dropped`. |
| After a change of cities the old return was re-labelled outbound, so suggested replacements failed with "already booked" | `bookings.slot` records the leg at booking time (migration adds the column; old rows fall back to the computed slot). A like-for-like swap keeps the leg it replaces. |
| Moving the start date forward did not flag a flight that lands before the trip starts | Outbound travel must depart on the start date or the day before and arrive on or after the start date (overnight trains still fit). |
| Activities were recommended after the return flight had left | `compare_options` and replacements skip activities that start within 60 min of arrival or end within 120 min of the return departure; a booking quote for one says why in a NOTE. |
| Unknown cities sharing three letters ("San Antonio", "Santa Fe") collided, and the second had no inventory | Unknown-city codes are 3 letters + 6 hex digits of the full name. Known cities keep their airport codes, so existing ids are unchanged. |
| Untagged cities had 5 activities; trips over 14 days had no activities after day 14 | A sixth general template is used only when a city's pool is short; activities are generated for every day of the trip. |
| `1e308`, `inf` or `NaN` budgets poisoned the overall budget; a year-9999 trip half-saved | Amounts must be finite, positive and at most ₹100 crore; dates must be in 2000–2099; `create_trip` and `update_trip` run in one transaction (nesting via savepoints). |
| Two concurrent `update_trip` calls could double-count the auto budget | The trip is read inside the write transaction, so the delta uses the current cap. |
| `approve_action` could report a committed charge as `FAILED_VERIFICATION` | Read-back and reconciliation run inside the approval transaction; a failed check rolls everything back. |
| Cancellation quotes rounded differently from the refund recorded | One helper computes refund and fee for quotes and execution; summaries show paise when present. |
| `cancel_booking` with a booking from another trip cancelled it anyway | Conflicting `trip_id` / `booking_id` is a plain error. |
| "Pushes the trip ₹X over budget" ignored money already overspent | Overspend is `price − remaining`, with no clamping at zero. |
| The day-by-day summary skipped days with nothing booked | Every day of the trip is listed, with empty `items` on free days. |

A second verification pass tightened the fixes:

| Issue | Fix |
|---|---|
| Bookings made before slots were stored | `migrate()` backfills `bookings.slot` once from the trip as it is. |
| Fingerprint could be fooled by a `|` in a city name; quotes from an older version had none | The fingerprint is JSON; a quote without one is stale. |
| A return and an activity quoted together, or travel booked between quote and approval, skipped the timing check | Quotes check the whole proposal against booked travel and record the clashes the traveller heard; approval refuses any new clash. Only travel that still fits the trip counts, so an obsolete leg cannot hide activities on new dates. |
| Outbound landing after the trip ends | Outbound must arrive between the start and end dates. |
| An outbound booking could be swapped for a return flight | `change_booking` keeps the leg's direction. |
| Deliberately hunted collisions between unknown-city codes | Unknown-city codes use 12 hex digits (48 bits). |
| A stay checking out on 1 Jan 2100 broke the summary | The 2000–2099 range applies to dates the user types, not to stored check-out dates. |

Third to fifth review passes (timing and itinerary sanity):

| Issue | Fix |
|---|---|
| Long-haul trips: nothing on the start date arrives in time | `ensure_trip` also generates previous-day departures, but only when no start-date departure lands by the end date. |
| Malformed inventory times (`null`, `[]`, `00:99`, `"x"`, `900`) crashed or invented clashes | Times are validated (`_safe_min`, `_clean_time`); bad values count as unknown and never reach tool output. |
| A one-day stay could check out on the start date | One shared checkout rule: `_stay_end = max(end, start + 1 day)`. |
| A return could leave before the outbound lands | `_leg_conflict` (120 min turnaround). Packages pick a compatible pair; quotes **and** approvals refuse an impossible pair; an existing one is listed in `needs_changing`. |
| After a city change the summary and portfolio still counted old bookings as coverage | `misfits()` lists bookings that no longer fit; `missing` ignores them; the portfolio never says "nothing requires a change" while any exist. |
| `update_trip` suggested the same first replacement twice, or an impossible flight pair | Each affected booking gets a distinct first choice; when both legs change, the first choices are the cheapest travellable pair; if none is left the booking says to cancel it. |
| `compare_options` ignored `top`, `needs_hotel`, or recommended the item already booked | `top` is respected (cheapest outside the top list is `cheapest_option`), no-hotel trips get a plain message, the current booking is shown as `currently_booked` and never recommended. |
| Activity comparison gave no warning when old travel no longer fit | The note names which check (arrival or departure) is missing because no fitting leg is booked. |
| `demo.py --interactive` crashed when a step was declined | Later steps check what was actually booked. |
| Replacement lists mixed flights that could not be travelled together | `_affected_bookings` plans transport first: when both legs change, every suggested flight works with the other leg's first choice; if no pair exists, both say so before any swap. Activity suggestions are checked against the proposed flights. |
| A confirmed activity that clashes with travel looked fine | `misfits()` lists it under `needs_changing` with the clash reason. |
| Times like `07:15:garbage` or `900` | Only strict `HH:MM` is a time; unknown times are `null` in the summary and sort last. |
| Two bookings could get the same `closest_match` | Two passes: distinct first choices, then closest matches that never take another booking's suggestion. |
| Comparing a slot whose booking no longer fits said "the only option that fits" | It says the booking no longer fits and how to cancel it. |
| Overnight travel read as arriving the same day | The summary adds the arrival date when it differs. |
| `compare_options` could recommend an outbound that no return can complete | An unbooked leg lists only options some opposite-leg option can complete; otherwise it explains why (turnaround rule, or no opposite leg under the current preferences). |
| Closest-match flights could not be travelled together, or clashed with the suggested activity | Closest matches are chosen as a pair; activity suggestions must fit every suggested leg. |
| A swap quote warned about an activity left in the old city | Activities that already need replacing are not timed against new travel. |
| A train with no train replacement was told "cancel" although a flight fitted | Replacements are the same kind first (spec), another mode only when nothing of that kind fits. |
| Changing to a non-refundable item said nothing | Change quotes say so and name the amount at risk. |
| Mixed-mode bookings (train out, flight back) hid a pair that worked | Transport replacements keep both modes in the pool and choose the cheapest travellable pair, preferring the booked modes. |
| A single changed leg was suggested although no opposite leg could complete the trip | It is suggested only when some opposite-leg option can pair with it; if the booked opposite leg is what blocks it, the note gives the two swaps in order. |
| Two unbooked legs were each recommended separately but could not be booked together | Every option names a compatible counterpart (`works_with_return` / `works_with_outbound`) and `pair_note` says which tool to use for each leg. |
| A transport preference silently blocked every pair | Notes say when relaxing the preference would produce a travellable pair. |
| Long-haul day trips needed a manual search for the day before | Previous-day departures are generated whenever no start-day outbound can pair with a return. |
| Correcting a rejected condition left its trip dropped | Condition-dropped trips are re-evaluated when the event changes again. |
| "Nothing booked yet" while a confirmed booking needed action | The headline says no confirmed booking fits the updated trip. |
| Approving an old quote after the budget was lowered, or after its condition went back to pending, charged without the new warning | Each quote records the risks the traveller heard (`risks`); approval refuses any new one and asks for a fresh quote. |
| `compare_options` suggested swaps a rejected condition would block | It returns cancellation guidance while the condition is rejected. |
| Older quotes without recorded warnings, swaps under a rejected condition in `update_trip`, comparisons on cancelled trips, a blank `condition_event` | Old quotes are stale; no paid swaps are offered while the condition is rejected; cancelled trips point to `create_trip`; a blank condition means none. |
| A quote approved after its disclosed overrun grew | Quotes record the overrun amounts (`overruns`); approval refuses if either grows. |
| Two trips on adjacent dates whose overnight flights overlapped were not a conflict | Conflict checks use each trip's occupied window, widened by its confirmed travel times. |
| Package availability depended on whether `compare_options` ran first | `build_packages` prepares the same inventory first, including previous-day departures. |
| Dropped trips were told to start again | Dropped trips point to `set_event_status` (the trip comes back); cancelled ones to `create_trip`. |
