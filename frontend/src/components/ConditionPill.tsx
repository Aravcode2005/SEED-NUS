// The IF/GO signature element. A trip that depends on news carries a pill:
//   IF  (dashed, yellow)  while the event is pending, with its likelihood
//   GO  (solid, green)    once it is confirmed
//   NO  (solid, red)      if it was rejected
import type { EventInfo } from "../api/types";
import { pct } from "../lib/format";
import { EVENT_STATUS } from "../lib/verdicts";

export function ConditionPill({ event, compact }: { event: EventInfo | null | undefined; compact?: boolean }) {
  if (!event) {
    return (
      <span className="pill pill--none" title="This trip doesn't depend on anything">
        <span className="pill__word">GO</span>
        {!compact && <span className="pill__text">No conditions</span>}
      </span>
    );
  }
  const s = EVENT_STATUS[event.status];
  const label = `${s.word}: ${event.description}${event.status === "pending" ? `, ${pct(event.likelihood)} likely` : ""}`;
  return (
    <span className={`pill pill--${event.status}`} title={label} aria-label={label}>
      <span className="pill__word">{s.word}</span>
      {!compact && <span className="pill__text">{event.description}</span>}
      {event.status === "pending" && <span className="pill__odds">{pct(event.likelihood)}</span>}
    </span>
  );
}
