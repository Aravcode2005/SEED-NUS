// Every trip as a boarding pass, filterable by where it stands.
import { useState } from "react";
import type { Trip } from "../api/types";
import { EmptyState, LoadingScreen } from "../components/States";
import { TripPass } from "../components/TripPass";
import { Button, PageHeader } from "../components/ui";
import { useActions } from "../state/actions";
import { usePortfolio } from "../state/portfolio";

const FILTERS: { id: string; label: string; match: (t: Trip) => boolean }[] = [
  { id: "all", label: "All", match: (t) => t.status !== "cancelled" && t.status !== "dropped" },
  { id: "booked", label: "Booked", match: (t) => t.status === "booked" },
  { id: "waiting", label: "Waiting on news", match: (t) => t.status === "waiting" },
  { id: "ready", label: "Ready to book", match: (t) => t.status === "eligible" },
  { id: "closed", label: "Closed", match: (t) => t.status === "cancelled" || t.status === "dropped" },
];

export function Trips() {
  const p = usePortfolio();
  const actions = useActions();
  const [filter, setFilter] = useState("all");
  if (p.loading || !p.status) return <LoadingScreen label="Loading trips" />;

  const booked = Object.fromEntries(p.status.trips.map((t) => [t.id, t.booked_value]));
  const active = FILTERS.find((f) => f.id === filter) ?? FILTERS[0];
  const shown = p.trips.filter(active.match);

  return (
    <div className="page">
      <PageHeader
        title="My trips"
        lede="Confirmed plans and the ones that depend on news."
        actions={
          <Button icon="plus" onClick={actions.openNewTrip}>
            Add a trip
          </Button>
        }
      />
      <div className="seg" role="tablist" aria-label="Filter trips">
        {FILTERS.map((f) => {
          const n = p.trips.filter(f.match).length;
          return (
            <button key={f.id} type="button" role="tab" aria-selected={filter === f.id} className={filter === f.id ? "is-on" : ""} onClick={() => setFilter(f.id)}>
              {f.label}
              <span className="seg__count">{n}</span>
            </button>
          );
        })}
      </div>

      {shown.length === 0 ? (
        <EmptyState
          icon="trips"
          title={p.trips.length === 0 ? "No trips yet" : `No trips here`}
          body={p.trips.length === 0 ? "Add a trip you might take, and what it depends on." : "Trips move between these tabs as news comes in and bookings happen."}
          action={p.trips.length === 0 && <Button icon="plus" onClick={actions.openNewTrip}>Add a trip</Button>}
        />
      ) : (
        <div className="passes">
          {shown.map((t) => (
            <TripPass
              key={t.id}
              trip={t}
              event={t.condition_event ? p.eventByKey[t.condition_event] : null}
              verdict={p.verdictByTrip[t.id]}
              bookedValue={booked[t.id] ?? 0}
            />
          ))}
        </div>
      )}
    </div>
  );
}
