// Pick a replacement for one booked item. The UI only lists real options from
// inventory; the server works out the fee and price difference in the quote.
import { useState } from "react";
import { api } from "../api/client";
import type { InventoryItem } from "../api/types";
import { money, parseDate, shortDate } from "../lib/format";
import { useAsync } from "../lib/useAsync";
import { useActions } from "../state/actions";
import { Icon, kindIcon } from "./Icon";
import { Sheet } from "./Sheet";
import { EmptyState, ErrorState, SkeletonCard } from "./States";
import { Badge, Button } from "./ui";

const group = (k: string) => (k === "flight" || k === "train" ? "transport" : k);

const label = (i: InventoryItem) =>
  !i.origin ? `${i.provider}, ${i.destination}` : `${i.provider} ${i.kind}, ${i.origin} to ${i.destination}`;

export function ModifySheet({ bookingId, item, pricePaid, onClose }: { bookingId: string; item: InventoryItem; pricePaid: number; onClose: () => void }) {
  const actions = useActions();
  const [selected, setSelected] = useState<string | null>(null);
  const { data, error, loading, reload } = useAsync(
    () => (!item.origin ? api.inventory({ destination: item.destination, kind: item.kind }) : api.inventory({ origin: item.origin, destination: item.destination })),
    bookingId,
  );

  // Same kind of thing (hotel for hotel, transport for transport), within a day of the original.
  const near = (d: string) => Math.abs(parseDate(d).getTime() - parseDate(item.depart_date).getTime()) <= 86_400_000;
  const options = (data ?? []).filter((o) => o.id !== item.id && group(o.kind) === group(item.kind) && near(o.depart_date));

  function quote() {
    if (!selected) return;
    onClose();
    void actions.review(() => api.requestModification(bookingId, selected));
  }

  return (
    <Sheet
      title="Change this booking"
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Keep current
          </Button>
          <Button onClick={quote} disabled={!selected}>
            Get a quote
          </Button>
        </>
      }
    >
      <div className="current-item">
        <Icon name={kindIcon(item.kind)} />
        <div>
          <p className="current-item__label">Currently booked</p>
          <p className="current-item__name">
            {label(item)}, {shortDate(item.depart_date)}
          </p>
          <p className="current-item__sub">Paid {money(pricePaid)}, {item.cancel_fee_pct}% fee to change</p>
        </div>
      </div>

      <p className="sheet__section-title">Alternatives</p>
      {loading && !data ? (
        <SkeletonCard lines={2} />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : options.length === 0 ? (
        <EmptyState icon="swap" title="No other options around these dates" body="Inventory has nothing comparable with seats left." />
      ) : (
        <div className="options" role="radiogroup" aria-label="Alternatives">
          {options.map((o) => (
            <label key={o.id} className={`option${selected === o.id ? " is-selected" : ""}`}>
              <input type="radio" name="alt" value={o.id} checked={selected === o.id} onChange={() => setSelected(o.id)} />
              <Icon name={kindIcon(o.kind)} />
              <span className="option__what">
                {label(o)}
                <span className="option__sub">
                  {shortDate(o.depart_date)}, {o.seats} left
                </span>
              </span>
              {o.refundable ? <Badge tone="green">Refundable</Badge> : <Badge tone="red">Non-refundable</Badge>}
              <span className="option__price">{money(o.price)}</span>
            </label>
          ))}
        </div>
      )}
      <p className="consent">
        <Icon name="shield" size={18} />
        <span>The quote shows the change fee and the price difference. Nothing is charged until you approve it.</span>
      </p>
    </Sheet>
  );
}
