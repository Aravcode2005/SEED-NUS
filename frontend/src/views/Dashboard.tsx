// Home: the whole plan in one sentence, the budget, the trips on a date strip,
// and what's waiting on you.
import type { ReactNode } from "react";
import type { Trip, TripVerdict, Verdict } from "../api/types";
import { BudgetRing } from "../components/BudgetRing";
import { ConditionPill } from "../components/ConditionPill";
import { EmptyState, LoadingScreen } from "../components/States";
import { Timeline } from "../components/Timeline";
import { Button, Card, CardHeader } from "../components/ui";
import { joinNames, money, pct, plural } from "../lib/format";
import { href, navigate } from "../lib/router";
import { VERDICTS } from "../lib/verdicts";
import { useActions } from "../state/actions";
import { usePortfolio } from "../state/portfolio";

// Each clause of the plan sentence: which verdicts it covers and how it reads.
const CLAUSES: { verdicts: Verdict[]; say: (names: ReactNode) => ReactNode }[] = [
  { verdicts: ["CANCEL_RECOMMENDED"], say: (n) => <>Cancel {n}.</> },
  { verdicts: ["BOOK_NOW"], say: (n) => <>Book {n} now.</> },
  { verdicts: ["HOLD_REFUNDABLE"], say: (n) => <>Hold a refundable booking for {n}.</> },
  { verdicts: ["WAIT"], say: (n) => <>Wait on {n}.</> },
  { verdicts: ["KEEP"], say: (n) => <>Keep {n} as booked.</> },
  { verdicts: ["SKIP_CONFLICT"], say: (n) => <>Skip {n}, the dates clash.</> },
  { verdicts: ["OVER_BUDGET"], say: (n) => <>{n} won't fit the budget.</> },
  { verdicts: ["NO_AVAILABILITY"], say: (n) => <>Nothing is available for {n}.</> },
];

function PlanSentence({ verdicts, tripById }: { verdicts: TripVerdict[]; tripById: Record<string, Trip> }) {
  const open = verdicts.filter((v) => v.verdict !== "CLOSED");
  if (open.length === 0) {
    return <h1 className="plan">Nothing planned yet. Add a trip and IF/GO will tell you when to book it.</h1>;
  }
  const name = (v: TripVerdict) => (
    <a key={v.trip_id} className={`plan__trip plan__trip--${VERDICTS[v.verdict].tone}`} href={href({ name: "trip", id: v.trip_id })}>
      {tripById[v.trip_id]?.destination ?? v.title}
    </a>
  );
  const clauses = CLAUSES.map((c) => ({ c, matches: open.filter((v) => c.verdicts.includes(v.verdict)) })).filter((x) => x.matches.length);

  return (
    <h1 className="plan">
      {clauses.map(({ c, matches }, i) => {
        const names = matches.map(name);
        const joined = names.flatMap((n, j) => (j === 0 ? [n] : [j === names.length - 1 ? " and " : ", ", n]));
        return (
          <span key={i} className="plan__clause" style={{ animationDelay: `${i * 90}ms` }}>
            {c.say(<>{joined}</>)}{" "}
          </span>
        );
      })}
    </h1>
  );
}

export function Dashboard() {
  const p = usePortfolio();
  const actions = useActions();
  if (p.loading || !p.status || !p.plan) return <LoadingScreen label="Loading your plan" />;

  const { status, plan, trips, tripById } = p;
  const pending = status.pending_approvals;
  const events = status.events;
  const conflictText = plan.conflicts.map((c) => {
    const hi = tripById[c.higher_priority]?.destination ?? c.higher_priority;
    const lo = tripById[c.lower_priority]?.destination ?? c.lower_priority;
    return `${hi} and ${lo} overlap, and ${hi} comes first.`;
  });

  return (
    <div className="dash">
      <section className="hero">
        <div className="hero__glow" aria-hidden="true" />
        <PlanSentence verdicts={plan.trips} tripById={tripById} />
        <p className="hero__sub">
          {pending.length > 0 ? `${plural(pending.length, "request is", "requests are")} waiting for your approval.` : "Nothing is waiting for your approval."}{" "}
          {conflictText.join(" ")}
        </p>
        <div className="hero__actions">
          <Button icon="decide" onClick={() => navigate({ name: "decisions" })}>
            See why
          </Button>
          <Button variant="secondary" icon="plus" onClick={actions.openNewTrip}>
            Add a trip
          </Button>
        </div>
      </section>

      <Card className="budget-card">
        <CardHeader title="Travel budget" aside={<a className="link" href={href({ name: "money" })}>Details</a>} />
        <BudgetRing spent={status.budget.net_spent} total={status.budget.total_budget} />
        <dl className="budget-card__rows">
          <div>
            <dt>Spent</dt>
            <dd>{money(status.budget.net_spent)}</dd>
          </div>
          <div>
            <dt>Budget</dt>
            <dd>{money(status.budget.total_budget)}</dd>
          </div>
        </dl>
      </Card>

      <Card className="dash__timeline">
        <CardHeader title="Your trips by date" aside={<a className="link" href={href({ name: "trips" })}>All trips</a>} />
        {trips.some((t) => t.status !== "cancelled" && t.status !== "dropped") ? (
          <Timeline trips={trips} conflicts={plan.conflicts} />
        ) : (
          <EmptyState icon="calendar" title="No upcoming trips" body="Trips you add appear here on a calendar strip." action={<Button small icon="plus" onClick={actions.openNewTrip}>Add a trip</Button>} />
        )}
      </Card>

      <Card>
        <CardHeader title="Waiting for your OK" aside={pending.length > 0 && <span className="count">{pending.length}</span>} />
        {pending.length === 0 ? (
          <EmptyState icon="shield" title="Nothing to approve" body="When IF/GO prepares a booking, cancellation or change, it waits here until you say yes." />
        ) : (
          <ul className="approvals">
            {pending.map((a) => (
              <li key={a.token}>
                <div className="approvals__text">
                  <span className="approvals__what">{a.summary.split(":")[0]}</span>
                  <span className="approvals__sub">{a.amount < 0 ? `${money(-a.amount)} back to you` : `${money(a.amount)} to pay`}</span>
                </div>
                <Button small onClick={() => actions.reviewPending(a)}>
                  Review
                </Button>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card>
        <CardHeader title="What you're waiting to hear" />
        {events.length === 0 ? (
          <EmptyState icon="bell" title="No conditions" body="Trips that depend on news, like a selection or an approval, show up here." />
        ) : (
          <ul className="conditions">
            {events.map((ev) => {
              const dependents = trips.filter((t) => t.condition_event === ev.key).map((t) => t.destination);
              return (
                <li key={ev.key}>
                  <ConditionPill event={ev} />
                  <p className="conditions__sub">
                    {dependents.length > 0 ? `${joinNames(dependents)} ${dependents.length === 1 ? "depends" : "depend"} on this.` : "No trip depends on this."}
                    {ev.status === "pending" && ` You put it at ${pct(ev.likelihood)}.`}
                  </p>
                </li>
              );
            })}
          </ul>
        )}
        {events.some((e) => e.status === "pending") && <p className="hint">Heard back? Use News at the top of the screen.</p>}
      </Card>
    </div>
  );
}
