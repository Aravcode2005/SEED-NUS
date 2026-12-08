// Step 2 of every money action. The server has prepared the action and
// returned a token plus a summary; nothing has been charged. Only the
// Approve button below can execute it. After executing, the server reads the
// records back and reconciles the ledger; we only say "done" if it verified.
import { useState } from "react";
import { api } from "../api/client";
import type { ApprovalResult, Authorization, InventoryItem } from "../api/types";
import { money, shortDate } from "../lib/format";
import { ACTION_WORDS } from "../lib/verdicts";
import { usePortfolio } from "../state/portfolio";
import { useToast } from "../state/toasts";
import { Icon, kindIcon } from "./Icon";
import { Sheet } from "./Sheet";
import { Badge, Button } from "./ui";

type Phase = "review" | "working" | "done" | "failed";

/** "Book X: A; B. Total 9400. WARNING: ... NOTE: ..." -> main text + notes */
function splitSummary(summary: string) {
  const [main, ...notes] = summary.split(/ (?=WARNING:|NOTE:)/);
  return { main, notes };
}

/** Booking summaries list "ID provider kind date = price" items; look each id up in the catalog. */
function bookedItems(main: string, catalog: Record<string, InventoryItem>): InventoryItem[] {
  const colon = main.indexOf(": ");
  if (colon < 0) return [];
  return main
    .slice(colon + 2)
    .replace(/\. Total .*$/, "")
    .split("; ")
    .map((part) => catalog[part.split(" ")[0]])
    .filter((i): i is InventoryItem => Boolean(i));
}

function amountLine(auth: Authorization): { label: string; value: string } {
  if (auth.action === "book") return { label: "You pay", value: money(auth.amount) };
  if (auth.amount < 0) return { label: "Back to you", value: money(-auth.amount) };
  return { label: auth.action === "modify" ? "You pay extra" : "You pay", value: money(auth.amount) };
}

export function ApprovalSheet({ auth, onClose }: { auth: Authorization; onClose: () => void }) {
  const { catalog, refresh } = usePortfolio();
  const toast = useToast();
  const [phase, setPhase] = useState<Phase>("review");
  const [result, setResult] = useState<ApprovalResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const words = ACTION_WORDS[auth.action];
  const { main, notes } = splitSummary(auth.summary);
  const items = auth.action === "book" ? bookedItems(main, catalog) : [];
  const amount = amountLine(auth);
  const token = auth.authorization_token;

  async function approve() {
    setPhase("working");
    try {
      const r = await api.approve(token);
      setResult(r);
      setPhase(r.result === "SUCCESS" ? "done" : "failed");
      if (r.result === "SUCCESS") toast(words.done, "success");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setPhase("failed");
    } finally {
      void refresh();
    }
  }

  async function decline() {
    setPhase("working");
    try {
      await api.reject(token);
      toast("Declined. Nothing was charged.", "info");
      onClose();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
      setPhase("review");
    } finally {
      void refresh();
    }
  }

  function dismiss() {
    if (phase === "review") toast("Saved for later. Find it under approvals on the home screen.", "info");
    onClose();
  }

  if (phase === "done" && result) {
    return (
      <Sheet title={words.done} onClose={onClose} footer={<Button onClick={onClose}>Done</Button>}>
        <div className="result result--ok">
          <span className="result__mark" aria-hidden="true">
            <Icon name="check" size={30} />
          </span>
          <p className="result__lead">The server re-read its records and everything matches.</p>
        </div>
        <ul className="result__list">
          {result.bookings.map((b) => {
            const item = catalog[b.inventory_id];
            return (
              <li key={b.id}>
                <Icon name={kindIcon(item?.kind ?? "flight")} size={18} />
                <span className="result__what">{item ? `${item.provider} ${item.kind}` : b.inventory_id}</span>
                <span className="result__id">{b.id}</span>
                <Badge tone={b.status === "confirmed" ? "green" : "neutral"}>{b.status}</Badge>
              </li>
            );
          })}
          <li>
            <Icon name="check" size={18} />
            <span className="result__what">Ledger matches bookings</span>
            <Badge tone="green">Balanced</Badge>
          </li>
        </ul>
        <p className="result__budget">
          Budget left: <strong>{money(result.budget.remaining)}</strong>
        </p>
      </Sheet>
    );
  }

  if (phase === "failed") {
    return (
      <Sheet title="That didn't go through" onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
        <div className="result result--bad" role="alert">
          <span className="result__mark" aria-hidden="true">
            <Icon name="alert" size={28} />
          </span>
          {error ? (
            <p className="result__lead">{error}</p>
          ) : (
            <>
              <p className="result__lead">The action ran, but the server could not verify it against its records. Don't rely on it until it's checked.</p>
              <ul className="result__problems">
                {result?.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            </>
          )}
        </div>
      </Sheet>
    );
  }

  const working = phase === "working";
  return (
    <Sheet
      title={words.title}
      onClose={dismiss}
      locked={working}
      footer={
        <>
          <Button variant="secondary" onClick={decline} disabled={working}>
            Decline
          </Button>
          <Button variant={auth.action === "cancel" ? "danger" : "primary"} onClick={approve} loading={working}>
            {auth.action === "book" ? `${words.approve} ${amount.value}` : words.approve}
          </Button>
        </>
      }
    >
      <div className="receipt">
        <div className="receipt__amount">
          <span>{amount.label}</span>
          <strong>{amount.value}</strong>
        </div>
        {items.length > 0 ? (
          <ul className="receipt__items">
            {items.map((i) => (
              <li key={i.id}>
                <Icon name={kindIcon(i.kind)} size={18} />
                <span className="receipt__what">
                  {!i.origin ? `${i.provider}, ${i.destination}` : `${i.origin} to ${i.destination}`}
                  <span className="receipt__sub">
                    {i.kind === "hotel" ? "Hotel" : i.kind === "activity" ? "Activity" : i.provider}, {shortDate(i.depart_date)}
                    {!i.refundable && <strong className="receipt__nonref">, non-refundable</strong>}
                  </span>
                </span>
                <span className="receipt__price">{money(i.price)}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="receipt__text">{main}</p>
        )}
      </div>
      {notes.map((n) => (
        <p key={n} className={`callout ${n.startsWith("WARNING") ? "callout--red" : "callout--yellow"}`}>
          <Icon name="alert" size={18} />
          {n.replace(/^(WARNING|NOTE): /, "")}
        </p>
      ))}
      <p className="consent">
        <Icon name="shield" size={18} />
        <span>
          Nothing is charged until you approve. Request <code>{token}</code> can be used once.
        </span>
      </p>
    </Sheet>
  );
}
