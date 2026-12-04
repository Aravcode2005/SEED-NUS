// Shown after recording news: which trips changed and what IF/GO recommends now.
import type { PlanAfterEvent } from "../api/types";
import { navigate } from "../lib/router";
import { ConditionPill } from "./ConditionPill";
import { Icon } from "./Icon";
import { Sheet } from "./Sheet";
import { StatusBadge, VerdictBadge } from "./VerdictBadge";
import { Button } from "./ui";

const SAID = { confirmed: "It happened", rejected: "It didn't happen", pending: "Back to undecided" } as const;

export function ChangesSheet({ result, onClose }: { result: PlanAfterEvent; onClose: () => void }) {
  const titles = Object.fromEntries(result.trips.map((t) => [t.trip_id, t.title]));
  const open = result.trips.filter((t) => t.verdict !== "CLOSED");

  return (
    <Sheet
      title="Plan updated"
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Close
          </Button>
          <Button
            onClick={() => {
              onClose();
              navigate({ name: "decisions" });
            }}
          >
            Open decisions
          </Button>
        </>
      }
    >
      <div className="news-recorded">
        <ConditionPill event={result.event} />
        <span>{SAID[result.event.status]}</span>
      </div>

      <p className="sheet__section-title">What changed</p>
      {result.status_changes.length === 0 ? (
        <p className="muted">No trip changed status.</p>
      ) : (
        <ul className="changes">
          {result.status_changes.map((c) => (
            <li key={c.trip_id}>
              <span className="changes__trip">{titles[c.trip_id] ?? c.trip_id}</span>
              <span className="changes__move">
                {c.from && <StatusBadge status={c.from} />}
                <Icon name="chevron" size={16} />
                <StatusBadge status={c.to} />
              </span>
            </li>
          ))}
        </ul>
      )}

      <p className="sheet__section-title">Recommendations now</p>
      <ul className="mini-verdicts">
        {open.map((t) => (
          <li key={t.trip_id}>
            <div className="mini-verdicts__head">
              <span>{t.title}</span>
              <VerdictBadge verdict={t.verdict} />
            </div>
            {t.reasons[0] && <p className="mini-verdicts__why">{t.reasons[0]}</p>}
          </li>
        ))}
      </ul>
    </Sheet>
  );
}
