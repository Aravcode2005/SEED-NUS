// How much of the shared budget is spent, as a ring. The ring draws in once
// when it first appears, then animates whenever the amount changes.
import { useEffect, useState } from "react";
import { money } from "../lib/format";

const R = 52;
const C = 2 * Math.PI * R;

export function BudgetRing({ spent, total }: { spent: number; total: number }) {
  const [drawn, setDrawn] = useState(false);
  useEffect(() => {
    const id = requestAnimationFrame(() => setDrawn(true));
    return () => cancelAnimationFrame(id);
  }, []);

  const share = total > 0 ? Math.max(0, spent / total) : 0;
  const over = share > 1;
  const offset = drawn ? C * (1 - Math.min(share, 1)) : C;
  const remaining = total - spent;

  return (
    <figure className="ring" aria-label={`${money(spent)} spent of ${money(total)}; ${money(remaining)} left`}>
      <svg viewBox="0 0 128 128" width="100%" height="100%" aria-hidden="true">
        <circle className="ring__track" cx="64" cy="64" r={R} />
        <circle
          className={`ring__value${over ? " is-over" : ""}`}
          cx="64"
          cy="64"
          r={R}
          strokeDasharray={C}
          strokeDashoffset={offset}
          transform="rotate(-90 64 64)"
        />
      </svg>
      <figcaption className="ring__center">
        <span className="ring__amount">{money(Math.abs(remaining))}</span>
        <span className="ring__label">{over ? "over budget" : "left"}</span>
      </figcaption>
    </figure>
  );
}
