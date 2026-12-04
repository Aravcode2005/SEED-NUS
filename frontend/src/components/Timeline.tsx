// A Flights-style date strip: one row per trip, one column per day.
// Days where two trips overlap are hatched, so clashes are visible at a glance.
import type { Conflict, Trip } from "../api/types";
import { parseDate } from "../lib/format";
import { href } from "../lib/router";
import { TRIP_STATUS } from "../lib/verdicts";

const DAY = 86_400_000;
const iso = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

export function Timeline({ trips, conflicts }: { trips: Trip[]; conflicts: Conflict[] }) {
  const active = trips.filter((t) => t.status !== "cancelled" && t.status !== "dropped");
  if (active.length === 0) return null;

  const first = new Date(Math.min(...active.map((t) => parseDate(t.start_date).getTime())) - DAY);
  const last = new Date(Math.max(...active.map((t) => parseDate(t.end_date).getTime())) + DAY);
  const days: Date[] = [];
  for (let t = first.getTime(); t <= last.getTime(); t += DAY) days.push(new Date(t));
  const col = (dateIso: string) => Math.round((parseDate(dateIso).getTime() - first.getTime()) / DAY);
  const today = iso(new Date());

  // For each trip, the days it overlaps with a trip that outranks it.
  const clashes = new Map<string, { from: string; to: string; withId: string }[]>();
  for (const c of conflicts) {
    const hi = active.find((t) => t.id === c.higher_priority);
    const lo = active.find((t) => t.id === c.lower_priority);
    if (!hi || !lo) continue;
    const from = hi.start_date > lo.start_date ? hi.start_date : lo.start_date;
    const to = hi.end_date < lo.end_date ? hi.end_date : lo.end_date;
    clashes.set(lo.id, [...(clashes.get(lo.id) ?? []), { from, to, withId: hi.id }]);
  }

  return (
    <div className="timeline" role="table" aria-label="Trips by date">
      <div className="timeline__grid" style={{ gridTemplateColumns: `minmax(7.5rem, 9rem) repeat(${days.length}, minmax(1.9rem, 1fr))` }}>
        <div className="timeline__corner" role="columnheader">
          {first.toLocaleDateString("en-IN", { month: "long", year: "numeric" })}
        </div>
        {days.map((d) => {
          const weekend = d.getDay() === 0 || d.getDay() === 6;
          return (
            <div key={d.getTime()} className={`timeline__day${weekend ? " is-weekend" : ""}${iso(d) === today ? " is-today" : ""}`} role="columnheader">
              <span className="timeline__dow">{d.toLocaleDateString("en-IN", { weekday: "narrow" })}</span>
              <span className="timeline__num">{d.getDate()}</span>
            </div>
          );
        })}

        {active.map((t, row) => {
          const start = col(t.start_date) + 2; // +2: grid lines are 1-based and column 1 is the label
          const end = col(t.end_date) + 3;
          const tone = TRIP_STATUS[t.status].tone;
          const gridRow = row + 2; // row 1 holds the day headers
          return (
            // display: contents, so each child below is placed on the outer grid
            <div className="timeline__row" role="row" key={t.id}>
              <a className="timeline__label" role="rowheader" style={{ gridRow, gridColumn: 1 }} href={href({ name: "trip", id: t.id })}>
                {t.destination}
              </a>
              <div className="timeline__track" style={{ gridRow, gridColumn: `2 / ${days.length + 2}` }} aria-hidden="true" />
              <a
                className={`timeline__bar timeline__bar--${tone}`}
                style={{ gridRow, gridColumn: `${start} / ${end}` }}
                href={href({ name: "trip", id: t.id })}
                role="cell"
                title={`${t.title}: ${TRIP_STATUS[t.status].label}`}
              >
                <span>{TRIP_STATUS[t.status].label}</span>
              </a>
              {(clashes.get(t.id) ?? []).map((c) => (
                <span
                  key={c.withId}
                  className="timeline__clash"
                  style={{ gridRow, gridColumn: `${col(c.from) + 2} / ${col(c.to) + 3}` }}
                  title={`Overlaps a higher-priority trip`}
                  aria-label="Dates overlap a higher-priority trip"
                />
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}
