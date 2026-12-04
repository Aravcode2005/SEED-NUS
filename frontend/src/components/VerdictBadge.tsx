import type { TripStatus, Verdict } from "../api/types";
import { TRIP_STATUS, VERDICTS } from "../lib/verdicts";
import { Badge } from "./ui";

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  const v = VERDICTS[verdict];
  return (
    <Badge tone={v.tone} icon={v.icon}>
      {v.label}
    </Badge>
  );
}

export function StatusBadge({ status }: { status: TripStatus }) {
  const s = TRIP_STATUS[status];
  return <Badge tone={s.tone}>{s.label}</Badge>;
}
