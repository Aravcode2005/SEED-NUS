// The only file that talks to the network. Every function maps to one route in
// ifgo/web.py, which maps to one function in ifgo/engine.py.
import type {
  ApprovalResult,
  Authorization,
  EventStatus,
  InventoryItem,
  InventoryKind,
  LedgerEntry,
  NewTripInput,
  PendingApproval,
  Plan,
  PlanAfterEvent,
  Reconciliation,
  Status,
  Trip,
  TripDetail,
} from "./types";

/** An error with a message that is safe to show to the traveller. */
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      // The backend rejects POSTs that are not JSON (CSRF protection), so
      // every POST sends a JSON body, even an empty one.
      headers: method === "POST" ? { "Content-Type": "application/json" } : undefined,
      body: method === "POST" ? JSON.stringify(body ?? {}) : undefined,
    });
  } catch {
    throw new ApiError("Can't reach the IF/GO server. Start it with: python -m ifgo.web", 0);
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    // Non-JSON response (e.g. proxy error page); handled below.
  }
  if (!res.ok) {
    const message =
      data && typeof data === "object" && "error" in data ? String((data as { error: unknown }).error) : null;
    throw new ApiError(message ?? `The server returned an error (${res.status}).`, res.status);
  }
  return data as T;
}

const get = <T>(path: string) => request<T>("GET", path);
const post = <T>(path: string, body?: unknown) => request<T>("POST", path, body);
const enc = encodeURIComponent;

export const api = {
  // reads
  trips: () => get<Trip[]>("/api/trips"),
  status: () => get<Status>("/api/status"),
  plan: () => get<Plan>("/api/plan"),
  catalog: () => get<InventoryItem[]>("/api/catalog"),
  trip: (id: string) => get<TripDetail>(`/api/trips/${enc(id)}`),
  approvals: () => get<PendingApproval[]>("/api/approvals"),
  ledger: () => get<LedgerEntry[]>("/api/ledger"),
  reconcile: () => get<Reconciliation>("/api/reconcile"),
  inventory: (q: { origin?: string | null; destination?: string; on_date?: string; kind?: InventoryKind }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v) params.set(k, v);
    return get<InventoryItem[]>(`/api/inventory?${params}`);
  },

  // writes that only prepare an action (nothing is charged)
  requestBooking: (trip_id: string, pkg: "recommended" | "cheapest" | "flexible" = "recommended") =>
    post<Authorization>("/api/requests/booking", { trip_id, package: pkg }),
  requestCancellation: (target: { trip_id: string } | { booking_id: string }) =>
    post<Authorization>("/api/requests/cancellation", target),
  requestModification: (booking_id: string, new_inventory_id: string) =>
    post<Authorization>("/api/requests/modification", { booking_id, new_inventory_id }),

  // writes that move money, only after the traveller approves
  approve: (token: string) => post<ApprovalResult>(`/api/approvals/${enc(token)}/approve`),
  reject: (token: string) => post<{ token: string; status: string }>(`/api/approvals/${enc(token)}/reject`),

  // planning
  replan: () => post<Plan>("/api/plan/replan"),
  setEvent: (key: string, status: EventStatus) => post<PlanAfterEvent>(`/api/events/${enc(key)}`, { status }),
  createTrip: (input: NewTripInput) => post<Trip>("/api/trips", input),
  resetDemo: () => post<Status>("/api/demo/reset"),
};
