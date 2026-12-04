// How each engine state is presented. Colour always comes with an icon and a
// label, so meaning never depends on colour alone.
import type { IconName } from "../components/Icon";
import type { EventStatus, TripStatus, Verdict } from "../api/types";

export type Tone = "blue" | "green" | "yellow" | "red" | "neutral";
export type VerdictGroup = "act" | "hold" | "set" | "blocked" | "closed";

export const VERDICTS: Record<Verdict, { label: string; tone: Tone; icon: IconName; group: VerdictGroup }> = {
  BOOK_NOW: { label: "Book now", tone: "blue", icon: "check", group: "act" },
  HOLD_REFUNDABLE: { label: "Hold refundable", tone: "yellow", icon: "shield", group: "act" },
  CANCEL_RECOMMENDED: { label: "Cancel advised", tone: "red", icon: "x", group: "act" },
  WAIT: { label: "Wait", tone: "yellow", icon: "clock", group: "hold" },
  KEEP: { label: "Keep", tone: "green", icon: "check", group: "set" },
  SKIP_CONFLICT: { label: "Skip, dates clash", tone: "red", icon: "alert", group: "blocked" },
  OVER_BUDGET: { label: "Over budget", tone: "red", icon: "alert", group: "blocked" },
  NO_AVAILABILITY: { label: "No availability", tone: "neutral", icon: "alert", group: "blocked" },
  CLOSED: { label: "Closed", tone: "neutral", icon: "x", group: "closed" },
};

export const TRIP_STATUS: Record<TripStatus, { label: string; tone: Tone }> = {
  waiting: { label: "Waiting on news", tone: "yellow" },
  eligible: { label: "Ready to book", tone: "blue" },
  booked: { label: "Booked", tone: "green" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  dropped: { label: "Dropped", tone: "neutral" },
};

export const EVENT_STATUS: Record<EventStatus, { word: string; tone: Tone }> = {
  pending: { word: "IF", tone: "yellow" },
  confirmed: { word: "GO", tone: "green" },
  rejected: { word: "NO", tone: "red" },
};

export const ACTION_WORDS = {
  book: { title: "Review booking", approve: "Approve and pay", done: "Booked and verified" },
  cancel: { title: "Review cancellation", approve: "Approve cancellation", done: "Cancelled and verified" },
  modify: { title: "Review change", approve: "Approve change", done: "Changed and verified" },
} as const;
