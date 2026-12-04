// One trip: the recommendation, its bookings (change or cancel each one), the
// money that moved for it, and the history of decisions with their reasons.
import { api } from "../api/client";
import { DecisionCard } from "../components/DecisionCard";
import { Icon, kindIcon } from "../components/Icon";
import { EmptyState, ErrorState, LoadingScreen } from "../components/States";
import { TripPass } from "../components/TripPass";
import { VerdictBadge } from "../components/VerdictBadge";
import { Badge, Button, Card, CardHeader } from "../components/ui";
import { money, shortDate, signedMoney, timestamp } from "../lib/format";
import { href } from "../lib/router";
import { useAsync } from "../lib/useAsync";
import { useActions } from "../state/actions";
import { usePortfolio } from "../state/portfolio";

const ENTRY_TONE = { charge: "blue", refund: "green", fee: "red" } as const;

export function TripDetail({ id }: { id: string }) {
  const p = usePortfolio();
  const actions = useActions();
  // Refetch whenever the shared data refreshes (p.version), e.g. after an approval.
  const { data, error, reload } = useAsync(() => api.trip(id), `${id}:${p.version}`);

  const back = (
    <a className="back" href={href({ name: "trips" })}>
      <Icon name="back" size={18} /> My trips
    </a>
  );

  if (error && !data) return <div className="page">{back}<ErrorState message={error} onRetry={reload} /></div>;
  if (!data || !p.status) return <LoadingScreen label="Loading trip" />;

  const { trip, condition, bookings, ledger, decision_history } = data;
  const verdict = p.verdictByTrip[trip.id];
  const bookedValue = p.status.trips.find((t) => t.id === trip.id)?.booked_value ?? 0;
  const net = ledger.reduce((s, e) => s + e.amount, 0);
  const canBook = trip.status === "eligible" || trip.status === "waiting";
  const confirmed = bookings.filter((b) => b.status === "confirmed");

  return (
    <div className="page">
      {back}
      <TripPass trip={trip} event={condition} verdict={verdict} bookedValue={bookedValue} large />

      <div className="detail">
        <div className="detail__main">
          {verdict && verdict.verdict !== "CLOSED" && <DecisionCard v={verdict} event={condition} onTripPage />}

          {canBook && (
            <Card className="fare-choice">
              <CardHeader title="Choose the fare type yourself" />
              <p className="muted">Book regardless of the recommendation. You still review the total before anything is charged.</p>
              <div className="fare-choice__buttons">
                <Button variant="secondary" disabled={actions.busy} onClick={() => void actions.review(() => api.requestBooking(trip.id, "cheapest"))}>
                  Cheapest fares
                </Button>
                <Button variant="secondary" icon="shield" disabled={actions.busy} onClick={() => void actions.review(() => api.requestBooking(trip.id, "flexible"))}>
                  Fully refundable fares
                </Button>
              </div>
            </Card>
          )}

          <Card>
            <CardHeader
              title="Bookings"
              aside={
                confirmed.length > 1 && (
                  <Button small variant="ghost" icon="x" disabled={actions.busy} onClick={() => void actions.review(() => api.requestCancellation({ trip_id: trip.id }))}>
                    Cancel whole trip
                  </Button>
                )
              }
            />
            {bookings.length === 0 ? (
              <EmptyState icon="trips" title="Nothing booked yet" body={canBook ? "Review the recommendation above to book this trip." : undefined} />
            ) : (
              <ul className="bookings">
                {bookings.map((b) => {
                  const item = p.catalog[b.inventory_id];
                  const live = b.status === "confirmed";
                  return (
                    <li key={b.id} className={live ? "" : "is-past"}>
                      <span className="bookings__icon">
                        <Icon name={kindIcon(item?.kind ?? "flight")} size={18} />
                      </span>
                      <span className="bookings__what">
                        {item ? (item.kind === "hotel" ? `${item.provider}, ${item.destination}` : `${item.provider}, ${item.origin} to ${item.destination}`) : b.inventory_id}
                        <span className="bookings__sub">
                          {item && shortDate(item.depart_date)}
                          {live ? `, paid ${money(b.price_paid)}` : `, ${money(b.refund)} refunded, ${money(b.fee)} fee`}
                        </span>
                      </span>
                      <Badge tone={live ? "green" : "neutral"}>{b.status}</Badge>
                      {live && item && (
                        <span className="bookings__actions">
                          <Button small variant="secondary" icon="swap" onClick={() => actions.openModify(b.id, item, b.price_paid)}>
                            Change
                          </Button>
                          <Button small variant="ghost" disabled={actions.busy} onClick={() => void actions.review(() => api.requestCancellation({ booking_id: b.id }))}>
                            Cancel
                          </Button>
                        </span>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </Card>
        </div>

        <aside className="detail__side">
          <Card>
            <CardHeader title="Money for this trip" />
            {ledger.length === 0 ? (
              <EmptyState icon="money" title="No money has moved" body="Charges, refunds and fees for this trip will be listed here." />
            ) : (
              <>
                <ul className="ledger-mini">
                  {ledger.map((e) => (
                    <li key={e.id}>
                      <Badge tone={ENTRY_TONE[e.entry_type]}>{e.entry_type}</Badge>
                      <span className="ledger-mini__note">{e.note}</span>
                      <span className="ledger-mini__amt">{signedMoney(e.amount)}</span>
                    </li>
                  ))}
                </ul>
                <p className="ledger-mini__total">
                  Net <strong>{money(net)}</strong> of {money(trip.budget_cap)} cap
                </p>
              </>
            )}
          </Card>

          <Card>
            <CardHeader title="Decision history" />
            {decision_history.length === 0 ? (
              <EmptyState icon="decide" title="No decisions logged yet" body="Use Re-check and log on the Decisions screen, or record news, to save the reasoning here." />
            ) : (
              <ol className="history">
                {decision_history.map((h, i) => (
                  <li key={i}>
                    <div className="history__head">
                      <VerdictBadge verdict={h.verdict} />
                      <time className="muted">{timestamp(h.ts)}</time>
                    </div>
                    <p className="history__why">{h.reasons.join(" ")}</p>
                  </li>
                ))}
              </ol>
            )}
          </Card>
        </aside>
      </div>
    </div>
  );
}
