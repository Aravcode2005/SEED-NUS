// A trip drawn as a boarding pass: route and dates on the main part, the
// condition and the engine's verdict on the tear-off stub.
import type { EventInfo, Trip, TripVerdict } from "../api/types";
import { cityCode, dateRange, dayCount, money, plural } from "../lib/format";
import { href } from "../lib/router";
import { ConditionPill } from "./ConditionPill";
import { Icon } from "./Icon";
import { StatusBadge, VerdictBadge } from "./VerdictBadge";
import { PriorityDots } from "./ui";

interface TripPassProps {
  trip: Trip;
  event?: EventInfo | null;
  verdict?: TripVerdict;
  bookedValue?: number;
  /** Render as a static header instead of a link. */
  large?: boolean;
}

export function TripPass({ trip, event, verdict, bookedValue = 0, large }: TripPassProps) {
  const closed = trip.status === "cancelled" || trip.status === "dropped";
  const capShare = trip.budget_cap > 0 ? Math.min(1, bookedValue / trip.budget_cap) : 0;

  const body = (
    <>
      <div className="pass__main">
        <div className="pass__top">
          <h3 className="pass__title">{trip.title}</h3>
          <StatusBadge status={trip.status} />
        </div>
        <div className="pass__route" aria-label={`${trip.origin} to ${trip.destination}`}>
          <span className="pass__city">
            <span className="pass__code">{cityCode(trip.origin)}</span>
            <span className="pass__name">{trip.origin}</span>
          </span>
          <span className="pass__path" aria-hidden="true">
            <Icon name="flight" size={18} />
          </span>
          <span className="pass__city pass__city--end">
            <span className="pass__code">{cityCode(trip.destination)}</span>
            <span className="pass__name">{trip.destination}</span>
          </span>
        </div>
        <div className="pass__meta">
          <span>
            <Icon name="calendar" size={16} />
            {dateRange(trip.start_date, trip.end_date)}, {plural(dayCount(trip.start_date, trip.end_date), "day")}
          </span>
        </div>
        <div className="pass__budget">
          <div className="meter" aria-hidden="true">
            <span className="meter__fill" style={{ width: `${capShare * 100}%` }} />
          </div>
          <span className="pass__budget-text">
            {bookedValue > 0 ? `${money(bookedValue)} booked` : "Nothing booked"} of {money(trip.budget_cap)} cap
          </span>
        </div>
      </div>
      <div className="pass__stub">
        <ConditionPill event={event} compact={!large} />
        <div className="pass__priority">
          <span className="pass__stub-label">Priority</span>
          <PriorityDots value={trip.priority} />
        </div>
        {verdict && !closed && <VerdictBadge verdict={verdict.verdict} />}
      </div>
    </>
  );

  const className = `pass${large ? " pass--large" : ""}${closed ? " is-closed" : ""}`;
  if (large) return <div className={className}>{body}</div>;
  return (
    <a className={className} href={href({ name: "trip", id: trip.id })}>
      {body}
    </a>
  );
}
