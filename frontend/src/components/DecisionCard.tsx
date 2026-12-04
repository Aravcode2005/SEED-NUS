// One engine verdict: what to do, why (the engine's own reasons), the
// itinerary behind it and the button that starts the action.
import { api } from "../api/client";
import type { EventInfo, TripVerdict } from "../api/types";
import { money } from "../lib/format";
import { href } from "../lib/router";
import { VERDICTS } from "../lib/verdicts";
import { useActions } from "../state/actions";
import { ConditionPill } from "./ConditionPill";
import { Itinerary } from "./Itinerary";
import { LossCompare } from "./LossCompare";
import { VerdictBadge } from "./VerdictBadge";
import { Button } from "./ui";

const PACKAGE_LABEL: Partial<Record<TripVerdict["verdict"], string>> = {
  BOOK_NOW: "Recommended itinerary",
  HOLD_REFUNDABLE: "Refundable itinerary to hold",
  WAIT: "Cheapest option if you wait",
  OVER_BUDGET: "Cheapest option available",
};

export function DecisionCard({ v, event, onTripPage }: { v: TripVerdict; event?: EventInfo | null; onTripPage?: boolean }) {
  const actions = useActions();
  const meta = VERDICTS[v.verdict];
  const pkg = v.recommended_package;
  const urgent = meta.group === "act";

  return (
    <article className={`decision decision--${meta.tone}`}>
      <header className="decision__head">
        <VerdictBadge verdict={v.verdict} />
        <ConditionPill event={event} compact />
      </header>
      {onTripPage ? (
        <h3 className="decision__title">What IF/GO recommends</h3>
      ) : (
        <h3 className="decision__title">
          <a href={href({ name: "trip", id: v.trip_id })}>{v.title}</a>
        </h3>
      )}

      {v.reasons.length > 0 && (
        <ul className="decision__reasons">
          {v.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}

      {v.verdict === "CANCEL_RECOMMENDED" && v.refund_estimate !== undefined && (
        <div className="figures">
          <div>
            <span>Back to you</span>
            <strong className="text-green">{money(v.refund_estimate)}</strong>
          </div>
          <div>
            <span>Cancellation fees</span>
            <strong className="text-red">{money(v.fee_estimate ?? 0)}</strong>
          </div>
        </div>
      )}

      {v.expected_loss_hold !== undefined && v.expected_loss_wait !== undefined && (
        <LossCompare hold={v.expected_loss_hold} wait={v.expected_loss_wait} />
      )}

      {pkg && PACKAGE_LABEL[v.verdict] &&
        (urgent ? (
          <div className="decision__pkg">
            <p className="decision__pkg-label">{PACKAGE_LABEL[v.verdict]}</p>
            <Itinerary pkg={pkg} />
          </div>
        ) : (
          <details className="decision__pkg">
            <summary>
              {PACKAGE_LABEL[v.verdict]}, {money(pkg.total)}
            </summary>
            <Itinerary pkg={pkg} />
          </details>
        ))}

      <footer className="decision__actions">
        {(v.verdict === "BOOK_NOW" || v.verdict === "HOLD_REFUNDABLE") && (
          <Button icon="check" disabled={actions.busy} onClick={() => void actions.review(() => api.requestBooking(v.trip_id))}>
            {v.verdict === "HOLD_REFUNDABLE" ? "Review refundable hold" : "Review booking"}
          </Button>
        )}
        {v.verdict === "CANCEL_RECOMMENDED" && (
          <Button variant="danger" icon="x" disabled={actions.busy} onClick={() => void actions.review(() => api.requestCancellation({ trip_id: v.trip_id }))}>
            Review cancellation
          </Button>
        )}
        {!onTripPage && (
          <a className="btn btn--ghost" href={href({ name: "trip", id: v.trip_id })}>
            {v.verdict === "KEEP" ? "Manage bookings" : "Open trip"}
          </a>
        )}
      </footer>
    </article>
  );
}
