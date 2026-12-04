// For a trip still waiting on news, the engine compares two expected losses:
// holding a refundable booking now vs waiting and paying more later.
import { money } from "../lib/format";

export function LossCompare({ hold, wait }: { hold: number; wait: number }) {
  const max = Math.max(hold, wait, 1);
  const rows = [
    { key: "hold", label: "Hold a refundable booking now", value: hold },
    { key: "wait", label: "Wait for the news", value: wait },
  ];
  const cheaper = hold < wait ? "hold" : "wait";
  return (
    <div className="loss">
      <p className="loss__title">Expected cost of guessing wrong</p>
      {rows.map((r) => (
        <div key={r.key} className={`loss__row${r.key === cheaper ? " is-best" : ""}`}>
          <span className="loss__label">
            {r.label}
            {r.key === cheaper && <span className="loss__tag">lower</span>}
          </span>
          <span className="loss__bar" aria-hidden="true">
            <span style={{ width: `${(r.value / max) * 100}%` }} />
          </span>
          <span className="loss__value">{money(r.value)}</span>
        </div>
      ))}
    </div>
  );
}
