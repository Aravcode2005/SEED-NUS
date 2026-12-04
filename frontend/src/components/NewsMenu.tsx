// "News" in the top bar: tell IF/GO what happened ("I got selected!").
// Each choice calls set_event_status, which re-plans every trip.
import { useEffect, useRef, useState } from "react";
import { pct } from "../lib/format";
import { useActions } from "../state/actions";
import { usePortfolio } from "../state/portfolio";
import { ConditionPill } from "./ConditionPill";
import { Icon } from "./Icon";
import { Button } from "./ui";

export function NewsMenu() {
  const { status } = usePortfolio();
  const actions = useActions();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const events = status?.events ?? [];
  const pending = events.filter((e) => e.status === "pending").length;

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const report = (key: string, s: "pending" | "confirmed" | "rejected") => {
    setOpen(false);
    void actions.reportNews(key, s);
  };

  return (
    <div className="news" ref={root}>
      <button type="button" className="news__button" aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen((o) => !o)}>
        <Icon name="bell" size={18} />
        <span>News</span>
        {pending > 0 && <span className="count">{pending}</span>}
      </button>
      {open && (
        <div className="news__panel" role="dialog" aria-label="Record news">
          <p className="news__heading">What are you waiting to hear?</p>
          {events.length === 0 && <p className="muted">No trips depend on anything yet.</p>}
          <ul className="news__list">
            {events.map((ev) => (
              <li key={ev.key} className="news__item">
                <ConditionPill event={ev} compact />
                <div className="news__text">
                  <span>{ev.description}</span>
                  <span className="news__sub">{ev.status === "pending" ? `You think it's ${pct(ev.likelihood)} likely` : ev.status === "confirmed" ? "It happened" : "It didn't happen"}</span>
                </div>
                <div className="news__actions">
                  {ev.status === "pending" ? (
                    <>
                      <Button small variant="secondary" onClick={() => report(ev.key, "rejected")}>
                        It didn't
                      </Button>
                      <Button small onClick={() => report(ev.key, "confirmed")}>
                        It happened
                      </Button>
                    </>
                  ) : (
                    <Button small variant="ghost" onClick={() => report(ev.key, "pending")}>
                      Undo
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="news__reset"
            onClick={() => {
              setOpen(false);
              actions.askReset();
            }}
          >
            Reset demo data
          </button>
        </div>
      )}
    </div>
  );
}
