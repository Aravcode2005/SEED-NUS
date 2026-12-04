// The decision engine's verdict for every trip, grouped by what you need to do.
import { useState } from "react";
import { api } from "../api/client";
import type { TripVerdict } from "../api/types";
import { DecisionCard } from "../components/DecisionCard";
import { Icon } from "../components/Icon";
import { EmptyState, LoadingScreen } from "../components/States";
import { Button, PageHeader } from "../components/ui";
import { dateRange } from "../lib/format";
import { VERDICTS, type VerdictGroup } from "../lib/verdicts";
import { usePortfolio } from "../state/portfolio";
import { useToast } from "../state/toasts";

const SECTIONS: { group: VerdictGroup; title: string; empty?: string }[] = [
  { group: "act", title: "Needs your OK", empty: "Nothing to act on right now." },
  { group: "hold", title: "Waiting for news" },
  { group: "set", title: "All set" },
  { group: "blocked", title: "Can't go ahead" },
];

export function Decisions() {
  const p = usePortfolio();
  const toast = useToast();
  const [saving, setSaving] = useState(false);
  if (p.loading || !p.plan) return <LoadingScreen label="Loading decisions" />;

  const event = (v: TripVerdict) => {
    const key = p.tripById[v.trip_id]?.condition_event;
    return key ? p.eventByKey[key] : null;
  };
  const closed = p.plan.trips.filter((v) => v.verdict === "CLOSED");

  async function recheck() {
    setSaving(true);
    try {
      await api.replan();
      await p.refresh();
      toast("Plan re-checked. The reasons are saved in each trip's history.", "success");
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="page">
      <PageHeader
        title="Decisions"
        lede="What IF/GO recommends for each trip, and the numbers behind it."
        actions={
          <Button variant="secondary" icon="refresh" loading={saving} onClick={recheck}>
            Re-check and log
          </Button>
        }
      />

      {p.plan.conflicts.map((c) => {
        const hi = p.tripById[c.higher_priority];
        const lo = p.tripById[c.lower_priority];
        if (!hi || !lo) return null;
        return (
          <p key={c.higher_priority + c.lower_priority} className="callout callout--yellow">
            <Icon name="calendar" size={18} />
            <span>
              <strong>{hi.destination}</strong> ({dateRange(hi.start_date, hi.end_date)}) and <strong>{lo.destination}</strong> ({dateRange(lo.start_date, lo.end_date)}) overlap. {hi.destination} has the higher priority.
            </span>
          </p>
        );
      })}

      {p.plan.trips.length === 0 && <EmptyState icon="decide" title="No trips to decide on" body="Add a trip and the engine will recommend when to book it." />}

      {SECTIONS.map((s) => {
        const items = p.plan!.trips.filter((v) => VERDICTS[v.verdict].group === s.group);
        if (items.length === 0 && !s.empty) return null;
        return (
          <section key={s.group} className="decision-group">
            <h2 className="decision-group__title">
              {s.title}
              <span className="seg__count">{items.length}</span>
            </h2>
            {items.length === 0 ? (
              <p className="muted">{s.empty}</p>
            ) : (
              <div className="decision-grid">
                {items.map((v) => (
                  <DecisionCard key={v.trip_id} v={v} event={event(v)} />
                ))}
              </div>
            )}
          </section>
        );
      })}

      {closed.length > 0 && (
        <details className="closed-trips">
          <summary>
            {closed.length} closed {closed.length === 1 ? "trip" : "trips"}
          </summary>
          <ul>
            {closed.map((v) => (
              <li key={v.trip_id}>
                {v.title} <span className="muted">({v.status})</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
