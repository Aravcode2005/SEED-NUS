// Shapes of the JSON the backend returns. Each type mirrors a dict built in
// ifgo/engine.py (or a table row from ifgo/db.py), so if the engine changes a
// field name, TypeScript points at every place in the UI that needs updating.

export type TripStatus = "waiting" | "eligible" | "booked" | "cancelled" | "dropped";
export type EventStatus = "pending" | "confirmed" | "rejected";
export type ActionKind = "book" | "cancel" | "modify";
export type InventoryKind = "flight" | "train" | "hotel" | "activity";
export type Verdict =
  | "BOOK_NOW"
  | "HOLD_REFUNDABLE"
  | "WAIT"
  | "KEEP"
  | "CANCEL_RECOMMENDED"
  | "SKIP_CONFLICT"
  | "OVER_BUDGET"
  | "NO_AVAILABILITY"
  | "CLOSED";

export interface Budget {
  total_budget: number;
  net_spent: number;
  remaining: number;
}

/** Row of the `trips` table (GET /api/trips). */
export interface Trip {
  id: string;
  title: string;
  origin: string;
  destination: string;
  start_date: string;
  end_date: string;
  budget_cap: number;
  priority: number;
  condition_event: string | null;
  needs_hotel: number;
  status: TripStatus;
  notes: string;
  created_at: string;
}

/** Row of the `events` table: something a trip depends on. */
export interface EventInfo {
  key: string;
  description: string;
  status: EventStatus;
  likelihood: number;
  updated_at?: string;
}

export interface PendingApproval {
  token: string;
  action: ActionKind;
  summary: string;
  amount: number;
  created_at: string;
}

/** engine.status() */
export interface Status {
  trips: {
    id: string;
    title: string;
    status: TripStatus;
    priority: number;
    start_date: string;
    end_date: string;
    condition_event: string | null;
    booked_value: number;
    condition_status: EventStatus | "none";
  }[];
  budget: Budget;
  pending_approvals: PendingApproval[];
  events: EventInfo[];
}

/** Row of the `inventory` table: a flight, train or hotel. */
export interface InventoryItem {
  id: string;
  kind: InventoryKind;
  provider: string;
  origin: string | null;
  destination: string;
  depart_date: string;
  arrive_date: string;
  price: number;
  seats: number;
  refundable: number;
  cancel_fee_pct: number;
  price_trend: number;
}

/** engine.Package.as_dict() */
export interface Package {
  label: "cheapest" | "flexible";
  total: number;
  fully_refundable: boolean;
  cancellation_cost_if_cancelled: number;
  expected_price_rise_if_waiting: number;
  items: Pick<
    InventoryItem,
    "id" | "kind" | "provider" | "origin" | "destination" | "depart_date" | "price" | "refundable" | "cancel_fee_pct" | "seats"
  >[];
}

/** One entry of evaluate_portfolio()["trips"]. CLOSED entries carry fewer fields. */
export interface TripVerdict {
  trip_id: string;
  title: string;
  status: TripStatus;
  priority: number;
  verdict: Verdict;
  reasons: string[];
  condition?: { key: string; status: EventStatus; likelihood: number } | null;
  recommended_package?: Package | null;
  refund_estimate?: number;
  fee_estimate?: number;
  expected_loss_hold?: number;
  expected_loss_wait?: number;
}

export interface Conflict {
  higher_priority: string;
  lower_priority: string;
  dates: string;
}

/** engine.evaluate_portfolio() */
export interface Plan {
  budget: Budget;
  conflicts: Conflict[];
  trips: TripVerdict[];
}

/** engine.set_event_status(): the new plan plus what changed. */
export interface PlanAfterEvent extends Plan {
  status_changes: { trip_id: string; from: TripStatus | null; to: TripStatus }[];
  event: EventInfo;
}

export interface Booking {
  id: string;
  trip_id: string;
  inventory_id: string;
  price_paid: number;
  status: "confirmed" | "cancelled" | "replaced";
  refund: number;
  fee: number;
  created_at: string;
  updated_at: string;
}

export interface LedgerEntry {
  id: number;
  ts: string;
  trip_id: string | null;
  booking_id: string | null;
  entry_type: "charge" | "refund" | "fee";
  amount: number;
  note: string;
}

/** engine.explain() */
export interface TripDetail {
  trip: Trip;
  condition: EventInfo | null;
  bookings: Booking[];
  ledger: LedgerEntry[];
  decision_history: { ts: string; verdict: Verdict; reasons: string[] }[];
}

/** engine._new_auth(): returned by every request_* call. Nothing is charged yet. */
export interface Authorization {
  authorization_token: string;
  action: ActionKind;
  summary: string;
  amount: number;
  next_step: string;
}

/** engine.reconcile() */
export interface Reconciliation extends Budget {
  balanced: boolean;
  ledger_net: number;
  active_bookings_value: number;
  fees_lost: number;
  per_trip: {
    trip_id: string;
    title: string;
    status: TripStatus;
    budget_cap: number;
    net_spent: number;
    within_cap: boolean;
  }[];
}

/** engine.approve_action(): runs the action, then reads it back to verify. */
export interface ApprovalResult {
  token: string;
  action: ActionKind;
  summary: string;
  result: "SUCCESS" | "FAILED_VERIFICATION";
  verified: boolean;
  problems: string[];
  bookings: Booking[];
  reconciliation: Reconciliation;
  budget: Budget;
}

export interface NewTripInput {
  title: string;
  origin: string;
  destination: string;
  start_date: string;
  end_date: string;
  budget_cap: number;
  priority: number;
  needs_hotel: boolean;
  condition_event?: string;
  condition_description?: string;
  likelihood?: number;
}
