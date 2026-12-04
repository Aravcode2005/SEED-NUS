// Register a possible trip, optionally tied to something uncertain.
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import { navigate } from "../lib/router";
import { usePortfolio } from "../state/portfolio";
import { useToast } from "../state/toasts";
import { Sheet } from "./Sheet";
import { Button } from "./ui";

const NEW = "__new__";
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 40);

export function NewTripSheet({ onClose }: { onClose: () => void }) {
  const { status, refresh } = usePortfolio();
  const toast = useToast();
  const events = status?.events ?? [];

  const [f, setF] = useState({
    title: "",
    origin: "",
    destination: "",
    start_date: "",
    end_date: "",
    budget_cap: "",
    priority: 3,
    needs_hotel: true,
    depends: "", // "" = unconditional, an event key, or NEW
    condition_description: "",
    likelihood: 50,
  });
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((prev) => ({ ...prev, [k]: v }));

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (f.end_date < f.start_date) return setError("The trip has to end on or after the day it starts.");
    if (f.depends === NEW && !f.condition_description.trim()) return setError("Describe what the trip depends on.");
    setError(null);
    setSaving(true);
    try {
      const condition =
        f.depends === NEW
          ? { condition_event: slug(f.condition_description), condition_description: f.condition_description.trim(), likelihood: f.likelihood / 100 }
          : f.depends
            ? { condition_event: f.depends }
            : {};
      const trip = await api.createTrip({
        title: f.title.trim(),
        origin: f.origin.trim(),
        destination: f.destination.trim(),
        start_date: f.start_date,
        end_date: f.end_date,
        budget_cap: Number(f.budget_cap),
        priority: f.priority,
        needs_hotel: f.needs_hotel,
        ...condition,
      });
      await refresh();
      toast("Trip added", "success");
      onClose();
      navigate({ name: "trip", id: trip.id });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Sheet title="Add a trip" onClose={onClose} locked={saving}>
      <form className="form" onSubmit={submit}>
        <label className="field">
          <span>What's the trip?</span>
          <input required value={f.title} onChange={(e) => set("title", e.target.value)} placeholder="Team offsite, Goa" />
        </label>
        <div className="form__row">
          <label className="field">
            <span>From</span>
            <input required value={f.origin} onChange={(e) => set("origin", e.target.value)} placeholder="Delhi" />
          </label>
          <label className="field">
            <span>To</span>
            <input required value={f.destination} onChange={(e) => set("destination", e.target.value)} placeholder="Goa" />
          </label>
        </div>
        <div className="form__row">
          <label className="field">
            <span>Leaving</span>
            <input required type="date" value={f.start_date} onChange={(e) => set("start_date", e.target.value)} />
          </label>
          <label className="field">
            <span>Back</span>
            <input required type="date" value={f.end_date} min={f.start_date || undefined} onChange={(e) => set("end_date", e.target.value)} />
          </label>
        </div>
        <div className="form__row">
          <label className="field">
            <span>Spend at most (₹)</span>
            <input required type="number" min={1} step={100} inputMode="numeric" value={f.budget_cap} onChange={(e) => set("budget_cap", e.target.value)} placeholder="15000" />
          </label>
          <fieldset className="field">
            <legend>How important?</legend>
            <div className="seg seg--small" role="radiogroup">
              {[1, 2, 3, 4, 5].map((p) => (
                <label key={p} className={f.priority === p ? "is-on" : ""}>
                  <input type="radio" name="priority" value={p} checked={f.priority === p} onChange={() => set("priority", p)} />
                  {p}
                </label>
              ))}
            </div>
          </fieldset>
        </div>
        <label className="switch">
          <input type="checkbox" checked={f.needs_hotel} onChange={(e) => set("needs_hotel", e.target.checked)} />
          <span className="switch__track" aria-hidden="true" />
          I need a hotel
        </label>
        <label className="field">
          <span>Only if…</span>
          <select value={f.depends} onChange={(e) => set("depends", e.target.value)}>
            <option value="">Nothing, the trip is confirmed</option>
            {events.map((ev) => (
              <option key={ev.key} value={ev.key}>
                {ev.description}
              </option>
            ))}
            <option value={NEW}>Something new…</option>
          </select>
        </label>
        {f.depends === NEW && (
          <div className="form__nested">
            <label className="field">
              <span>What has to happen?</span>
              <input value={f.condition_description} onChange={(e) => set("condition_description", e.target.value)} placeholder="Manager approves the offsite" />
            </label>
            <label className="field">
              <span>How likely is it? {f.likelihood}%</span>
              <input type="range" min={0} max={100} step={5} value={f.likelihood} onChange={(e) => set("likelihood", Number(e.target.value))} />
            </label>
          </div>
        )}
        {error && (
          <p className="callout callout--red" role="alert">
            {error}
          </p>
        )}
        <div className="form__actions">
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" loading={saving}>
            Add trip
          </Button>
        </div>
      </form>
    </Sheet>
  );
}
