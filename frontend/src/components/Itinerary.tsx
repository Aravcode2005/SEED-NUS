// The flights/trains/hotel that make up a recommended package.
import type { Package } from "../api/types";
import { money, shortDate } from "../lib/format";
import { Icon, kindIcon } from "./Icon";
import { Badge } from "./ui";

export function Itinerary({ pkg }: { pkg: Package }) {
  return (
    <div className="itinerary">
      <ul className="itinerary__list">
        {pkg.items.map((i) => (
          <li key={i.id} className="itinerary__item">
            <span className="itinerary__icon">
              <Icon name={kindIcon(i.kind)} size={18} />
            </span>
            <span className="itinerary__what">
              <span className="itinerary__route">
                {!i.origin ? `${i.provider}, ${i.destination}` : `${i.origin} to ${i.destination}`}
              </span>
              <span className="itinerary__sub">
                {i.kind === "hotel" ? "Check-in" : i.kind === "activity" ? "Activity" : i.provider} {shortDate(i.depart_date)}
                {i.seats <= 4 && <span className="itinerary__scarce"> {i.seats} left</span>}
              </span>
            </span>
            {!i.refundable && <Badge tone="red">Non-refundable</Badge>}
            <span className="itinerary__price">{money(i.price)}</span>
          </li>
        ))}
      </ul>
      <div className="itinerary__total">
        <span>{pkg.fully_refundable ? "Total, fully refundable" : "Total"}</span>
        <strong>{money(pkg.total)}</strong>
      </div>
    </div>
  );
}
