// Where the money went: totals, the reconciliation check, spending over time,
// each trip against its cap, and the full ledger.
import { api } from "../api/client";
import type { LedgerEntry, Reconciliation } from "../api/types";
import { Icon } from "../components/Icon";
import { SpendChart } from "../components/SpendChart";
import { EmptyState, ErrorState, LoadingScreen } from "../components/States";
import { Badge, Card, CardHeader, PageHeader } from "../components/ui";
import { money, signedMoney, timestamp } from "../lib/format";
import { useAsync } from "../lib/useAsync";
import { usePortfolio } from "../state/portfolio";

const ENTRY = {
  charge: { tone: "blue", label: "Charge" },
  refund: { tone: "green", label: "Refund" },
  fee: { tone: "red", label: "Fee" },
} as const;

export function Money() {
  const p = usePortfolio();
  const { data, error, reload } = useAsync(() => Promise.all([api.ledger(), api.reconcile()]), p.version);

  if (error && !data) return <div className="page"><ErrorState message={error} onRetry={reload} /></div>;
  if (!data) return <LoadingScreen label="Loading money" />;
  const [ledger, rec] = data;

  return (
    <div className="page">
      <PageHeader title="Money" lede="Every charge, refund and fee, checked against your bookings." />
      <Totals ledger={ledger} rec={rec} />

      <div className="money-grid">
        <Card className="money-grid__chart">
          <CardHeader title="Running total spent" />
          {ledger.length === 0 ? (
            <EmptyState icon="money" title="No money has moved yet" body="Approve a booking and each charge, refund and fee will appear here." />
          ) : (
            <SpendChart entries={ledger} budget={rec.total_budget} />
          )}
        </Card>

        <Card>
          <CardHeader title="Each trip against its cap" />
          <ul className="caps">
            {rec.per_trip.map((t) => {
              const share = t.budget_cap > 0 ? t.net_spent / t.budget_cap : 0;
              return (
                <li key={t.trip_id} title={`${t.title}: ${money(t.net_spent)} of ${money(t.budget_cap)}`}>
                  <div className="caps__head">
                    <span className="caps__name">{t.title}</span>
                    <span className="caps__value">
                      {money(t.net_spent)} <span className="muted">of {money(t.budget_cap)}</span>
                    </span>
                  </div>
                  <div className="meter">
                    <span className={`meter__fill${t.within_cap ? "" : " is-over"}`} style={{ width: `${Math.min(1, Math.max(0, share)) * 100}%` }} />
                  </div>
                  {!t.within_cap && (
                    <span className="caps__warn">
                      <Icon name="alert" size={14} /> Over cap by {money(t.net_spent - t.budget_cap)}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      </div>

      <Card>
        <CardHeader title="Ledger" aside={<span className="muted">{ledger.length} entries</span>} />
        {ledger.length === 0 ? (
          <EmptyState icon="money" title="The ledger is empty" body="Nothing has been charged or refunded yet." />
        ) : (
          <div className="table-wrap">
            <table className="ledger">
              <thead>
                <tr>
                  <th scope="col">Entry</th>
                  <th scope="col">Type</th>
                  <th scope="col">Trip</th>
                  <th scope="col">What</th>
                  <th scope="col" className="num">
                    Amount
                  </th>
                </tr>
              </thead>
              <tbody>
                {ledger.map((e) => (
                  <tr key={e.id}>
                    <td data-label="Entry">
                      <span className="ledger__id">#{e.id}</span>
                      <span className="ledger__time">{timestamp(e.ts)}</span>
                    </td>
                    <td data-label="Type">
                      <Badge tone={ENTRY[e.entry_type].tone}>{ENTRY[e.entry_type].label}</Badge>
                    </td>
                    <td data-label="Trip">{(e.trip_id && p.tripById[e.trip_id]?.destination) || e.trip_id || "None"}</td>
                    <td data-label="What">{e.note}</td>
                    <td data-label="Amount" className="num">
                      {signedMoney(e.amount)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

function Totals({ ledger, rec }: { ledger: LedgerEntry[]; rec: Reconciliation }) {
  const sum = (type: LedgerEntry["entry_type"]) => ledger.filter((e) => e.entry_type === type).reduce((s, e) => s + e.amount, 0);
  const charged = sum("charge");
  const refunded = -sum("refund");
  const fees = sum("fee");

  return (
    <div className="totals">
      <div className="totals__main card">
        <p className="totals__label">Spent so far</p>
        <p className="totals__big">{money(rec.net_spent)}</p>
        <p className="muted">
          {money(rec.remaining)} left of {money(rec.total_budget)}
        </p>
        <dl className="totals__flow">
          <div>
            <dt>Charged</dt>
            <dd>{money(charged)}</dd>
          </div>
          <div>
            <dt>Refunded</dt>
            <dd className="text-green">{signedMoney(-refunded)}</dd>
          </div>
          <div>
            <dt>Fees</dt>
            <dd className="text-red">{signedMoney(fees)}</dd>
          </div>
        </dl>
      </div>
      <div className={`reconcile card${rec.balanced ? " is-ok" : " is-bad"}`} role="status">
        <span className="reconcile__mark">
          <Icon name={rec.balanced ? "check" : "alert"} size={22} />
        </span>
        <div>
          <p className="reconcile__title">{rec.balanced ? "Books balance" : "Books don't balance"}</p>
          <p className="reconcile__eq">
            {money(rec.active_bookings_value)} in active bookings + {money(rec.fees_lost)} in fees = {money(rec.ledger_net)} in the ledger
          </p>
          <p className="muted">Checked by the server after every approved action.</p>
        </div>
      </div>
    </div>
  );
}
