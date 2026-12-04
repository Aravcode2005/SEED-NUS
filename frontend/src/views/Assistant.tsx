// A chat-style way to use IF/GO. It is NOT an AI: it recognises a fixed set of
// requests (by keywords or the suggestion chips) and answers each one with
// live data from the API. Money actions still go through the approval sheet.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api } from "../api/client";
import type { EventStatus, Trip } from "../api/types";
import { ConditionPill } from "../components/ConditionPill";
import { Icon } from "../components/Icon";
import { VerdictBadge } from "../components/VerdictBadge";
import { Button } from "../components/ui";
import { joinNames, money, pct } from "../lib/format";
import { href } from "../lib/router";
import { VERDICTS } from "../lib/verdicts";
import { useActions, type Actions } from "../state/actions";
import { usePortfolio } from "../state/portfolio";

interface Message {
  id: number;
  from: "you" | "ifgo";
  body: ReactNode;
}

// Kept outside the component so the conversation survives switching screens.
let history: Message[] = [];
let nextId = 1;

const SUGGESTIONS = [
  "What should I do next?",
  "Show my trips",
  "What am I waiting on?",
  "Any date clashes?",
  "Where did my money go?",
  "Anything to approve?",
];

type Reply = (ctx: { trips: Trip[]; actions: Actions; text: string }) => Promise<ReactNode>;

function findTrip(text: string, trips: Trip[]): Trip | undefined {
  const t = text.toLowerCase();
  return trips.find((trip) => t.includes(trip.destination.toLowerCase()) || t.includes(trip.id.toLowerCase()));
}

const replies: Record<string, Reply> = {
  async next({ actions }) {
    const plan = await api.plan();
    const act = plan.trips.filter((v) => VERDICTS[v.verdict].group === "act");
    const waiting = plan.trips.filter((v) => v.verdict === "WAIT");
    return (
      <>
        <p>{act.length ? "Here's what needs you now:" : "Nothing needs action right now."}</p>
        {act.length > 0 && (
          <ul className="chat-list">
            {act.map((v) => (
              <li key={v.trip_id}>
                <VerdictBadge verdict={v.verdict} />
                <span className="chat-list__what">{v.title}</span>
                <Button
                  small
                  variant={v.verdict === "CANCEL_RECOMMENDED" ? "danger" : "primary"}
                  onClick={() =>
                    void actions.review(() => (v.verdict === "CANCEL_RECOMMENDED" ? api.requestCancellation({ trip_id: v.trip_id }) : api.requestBooking(v.trip_id)))
                  }
                >
                  Review
                </Button>
              </li>
            ))}
          </ul>
        )}
        {waiting.length > 0 && <p>Waiting on news for {joinNames(waiting.map((v) => v.title))}. Booking those now would risk money on a trip that may not happen.</p>}
        <p>
          <a href={href({ name: "decisions" })}>See the reasons behind each one</a>
        </p>
      </>
    );
  },

  async trips() {
    const [trips, status] = await Promise.all([api.trips(), api.status()]);
    const events = Object.fromEntries(status.events.map((e) => [e.key, e]));
    if (trips.length === 0) return <p>You haven't added any trips yet.</p>;
    return (
      <>
        <p>You have {trips.length} trips:</p>
        <ul className="chat-list">
          {trips.map((t) => (
            <li key={t.id}>
              <ConditionPill event={t.condition_event ? events[t.condition_event] : null} compact />
              <a className="chat-list__what" href={href({ name: "trip", id: t.id })}>
                {t.title}
              </a>
              <span className="muted">{t.status}</span>
            </li>
          ))}
        </ul>
      </>
    );
  },

  async waiting({ actions }) {
    const status = await api.status();
    const pending = status.events.filter((e) => e.status === "pending");
    if (pending.length === 0) return <p>You're not waiting on any news. Every condition has been decided.</p>;
    return (
      <>
        <p>You're waiting to hear about:</p>
        <ul className="chat-list">
          {pending.map((e) => (
            <li key={e.key}>
              <span className="chat-list__what">
                {e.description} <span className="muted">({pct(e.likelihood)} likely)</span>
              </span>
              <Button small variant="secondary" onClick={() => void actions.reportNews(e.key, "rejected")}>
                It didn't
              </Button>
              <Button small onClick={() => void actions.reportNews(e.key, "confirmed")}>
                It happened
              </Button>
            </li>
          ))}
        </ul>
      </>
    );
  },

  async clashes({ trips }) {
    const plan = await api.plan();
    if (plan.conflicts.length === 0) return <p>No two trips overlap.</p>;
    const name = (id: string) => trips.find((t) => t.id === id)?.destination ?? id;
    return (
      <>
        {plan.conflicts.map((c) => (
          <p key={c.higher_priority + c.lower_priority}>
            {name(c.higher_priority)} and {name(c.lower_priority)} overlap ({c.dates}). {name(c.higher_priority)} has the higher priority, so it wins if both go ahead.
          </p>
        ))}
      </>
    );
  },

  async money() {
    const rec = await api.reconcile();
    return (
      <>
        <p>
          You've spent {money(rec.net_spent)} of {money(rec.total_budget)}, so {money(rec.remaining)} is left. {money(rec.active_bookings_value)} is in active bookings and{" "}
          {money(rec.fees_lost)} went on cancellation fees.
        </p>
        <p>{rec.balanced ? "The ledger matches the bookings exactly." : "Warning: the ledger does not match the bookings."}</p>
        <p>
          <a href={href({ name: "money" })}>Open the full ledger</a>
        </p>
      </>
    );
  },

  async approvals({ actions }) {
    const pending = await api.approvals();
    if (pending.length === 0) return <p>Nothing is waiting for your approval.</p>;
    return (
      <ul className="chat-list">
        {pending.map((a) => (
          <li key={a.token}>
            <span className="chat-list__what">{a.summary.split(":")[0]}</span>
            <Button small onClick={() => actions.reviewPending(a)}>
              Review
            </Button>
          </li>
        ))}
      </ul>
    );
  },

  async book({ trips, actions, text }) {
    const trip = findTrip(text, trips);
    if (!trip) return <p>Which trip? Mention its destination, for example "book Mumbai".</p>;
    await actions.review(() => api.requestBooking(trip.id));
    return <p>I've prepared the booking for {trip.title}. Check the total in the sheet. Nothing is charged until you approve it.</p>;
  },

  async cancel({ trips, actions, text }) {
    const trip = findTrip(text, trips);
    if (!trip) return <p>Which trip? Mention its destination, for example "cancel Bangalore".</p>;
    await actions.review(() => api.requestCancellation({ trip_id: trip.id }));
    return <p>I've prepared the cancellation for {trip.title}, with the refund and fees. Nothing changes until you approve it.</p>;
  },

  async why({ trips, text }) {
    const trip = findTrip(text, trips);
    if (!trip) return <p>Which trip? Mention its destination, for example "why Pune?".</p>;
    const plan = await api.plan();
    const v = plan.trips.find((x) => x.trip_id === trip.id);
    if (!v || v.reasons.length === 0) return <p>{trip.title} is closed, so there's no current recommendation.</p>;
    return (
      <>
        <p>
          <VerdictBadge verdict={v.verdict} /> for {trip.title}, because:
        </p>
        <ul className="chat-reasons">
          {v.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      </>
    );
  },

  async news({ actions, text }) {
    const status = await api.status();
    const negative = /(not selected|didn't|did not|rejected|declined|no luck)/.test(text);
    const words = text.toLowerCase().split(/\W+/).filter((w) => w.length > 3);
    const match = status.events.find((e) => words.some((w) => e.description.toLowerCase().includes(w) || e.key.includes(w)));
    if (!match) return replies.waiting({ actions, text, trips: [] });
    const outcome: EventStatus = negative ? "rejected" : "confirmed";
    return (
      <>
        <p>
          Did I get that right? "{match.description}" {negative ? "didn't happen" : "happened"}.
        </p>
        <div className="chat-actions">
          <Button small onClick={() => void actions.reportNews(match.key, outcome)}>
            Yes, update my plan
          </Button>
        </div>
      </>
    );
  },
};

function intent(text: string): keyof typeof replies | null {
  const t = text.toLowerCase();
  if (/\b(book|reserve)\b/.test(t) && !/should/.test(t)) return "book";
  if (/\bcancel\b/.test(t)) return "cancel";
  if (/\bwhy\b/.test(t)) return "why";
  if (/(selected|accepted|approved|got in|it happened|not selected|didn't get|rejected)/.test(t)) return "news";
  if (/(money|spent|spend|ledger|budget|refund|fee)/.test(t)) return "money";
  if (/(clash|conflict|overlap)/.test(t)) return "clashes";
  if (/(approv|pending)/.test(t)) return "approvals";
  if (/(waiting|news|condition|depend)/.test(t)) return "waiting";
  if (/(trip|status|overview|going on)/.test(t)) return "trips";
  if (/(next|should|recommend|plan|do\b)/.test(t)) return "next";
  return null;
}

export function Assistant() {
  const { trips } = usePortfolio();
  const actions = useActions();
  const [messages, setMessages] = useState<Message[]>(history);
  const [text, setText] = useState("");
  const [thinking, setThinking] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  const push = (m: Omit<Message, "id">) =>
    setMessages((list) => {
      history = [...list, { ...m, id: nextId++ }];
      return history;
    });

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, thinking]);

  async function ask(question: string) {
    const q = question.trim();
    if (!q || thinking) return;
    setText("");
    push({ from: "you", body: <p>{q}</p> });
    const which = intent(q);
    if (!which) {
      push({
        from: "ifgo",
        body: (
          <>
            <p>I can't answer that one. I understand requests like these:</p>
            <div className="chips">
              {SUGGESTIONS.map((s) => (
                <button key={s} type="button" className="chip" onClick={() => void ask(s)}>
                  {s}
                </button>
              ))}
            </div>
          </>
        ),
      });
      return;
    }
    setThinking(true);
    try {
      push({ from: "ifgo", body: await replies[which]({ trips, actions, text: q }) });
    } catch (e) {
      push({ from: "ifgo", body: <p className="text-red">{e instanceof Error ? e.message : String(e)}</p> });
    } finally {
      setThinking(false);
    }
  }

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    void ask(text);
  }

  return (
    <div className="assistant">
      <header className="assistant__header">
        <h1 className="page-header__title">Assistant</h1>
        <p className="page-header__lede">Ask about your trips in plain words. Answers come straight from your live IF/GO data.</p>
      </header>

      <div className="assistant__thread" aria-live="polite">
        {messages.length === 0 && (
          <div className="assistant__welcome">
            <span className="assistant__spark" aria-hidden="true">
              <Icon name="assistant" size={28} />
            </span>
            <p className="assistant__hello">What would you like to know?</p>
            <div className="chips chips--center">
              {SUGGESTIONS.map((s) => (
                <button key={s} type="button" className="chip" onClick={() => void ask(s)}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <div key={m.id} className={`bubble bubble--${m.from}`}>
            {m.from === "ifgo" && (
              <span className="bubble__avatar" aria-hidden="true">
                <Icon name="assistant" size={16} />
              </span>
            )}
            <div className="bubble__body">{m.body}</div>
          </div>
        ))}
        {thinking && (
          <div className="bubble bubble--ifgo">
            <span className="bubble__avatar" aria-hidden="true">
              <Icon name="assistant" size={16} />
            </span>
            <div className="bubble__body typing" aria-label="Looking that up">
              <span />
              <span />
              <span />
            </div>
          </div>
        )}
        <div ref={end} />
      </div>

      <form className="composer" onSubmit={submit}>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder='Try "why Pune?" or "I got selected for the hackathon"' aria-label="Message" />
        <button type="submit" className="composer__send" disabled={!text.trim() || thinking} aria-label="Send">
          <Icon name="send" size={18} />
        </button>
      </form>
      <p className="assistant__note">
        <Icon name="info" size={14} /> This assistant follows fixed commands, it isn't AI. For open conversation, connect Claude to IF/GO over MCP.
      </p>
    </div>
  );
}
