// Running total of money spent after each ledger entry, against the budget.
// One series, so no legend: the card title names it. Hover (or tap) shows the
// entry behind each step. The ledger table below is the accessible text view.
import { useState, type PointerEvent } from "react";
import type { LedgerEntry } from "../api/types";
import { money, signedMoney } from "../lib/format";

const W = 640;
const H = 220;
const PAD = { top: 16, right: 16, bottom: 28, left: 52 };

const compact = (n: number) => (Math.abs(n) >= 1000 ? `₹${(n / 1000).toFixed(n % 1000 === 0 ? 0 : 1)}k` : `₹${Math.round(n)}`);

export function SpendChart({ entries, budget }: { entries: LedgerEntry[]; budget: number }) {
  const [hover, setHover] = useState<number | null>(null);

  // points[0] is the starting point (nothing spent); points[i] follows entries[i-1].
  const totals = entries.reduce<number[]>((acc, e) => [...acc, acc[acc.length - 1] + e.amount], [0]);
  const yMax = Math.max(budget, ...totals) * 1.1 || 1;
  const innerW = W - PAD.left - PAD.right;
  const innerH = H - PAD.top - PAD.bottom;
  const x = (i: number) => PAD.left + (totals.length > 1 ? (i / (totals.length - 1)) * innerW : innerW / 2);
  const y = (v: number) => PAD.top + innerH - (Math.max(0, v) / yMax) * innerH;

  // Step line: money changes at an entry, then stays flat until the next one.
  let line = `M ${x(0)} ${y(totals[0])}`;
  for (let i = 1; i < totals.length; i++) line += ` H ${x(i)} V ${y(totals[i])}`;
  const area = `${line} V ${y(0)} H ${x(0)} Z`;
  const ticks = [0, yMax / 2, budget].filter((v, i, a) => a.indexOf(v) === i);

  function onMove(e: PointerEvent<SVGSVGElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * W;
    const i = Math.round(((px - PAD.left) / innerW) * (totals.length - 1));
    setHover(i >= 1 && i < totals.length ? i : null);
  }

  const entry = hover !== null ? entries[hover - 1] : null;

  return (
    <div className="spend">
      <svg viewBox={`0 0 ${W} ${H}`} className="spend__svg" onPointerMove={onMove} onPointerLeave={() => setHover(null)} role="img" aria-label={`Running total reaches ${money(totals[totals.length - 1])} after ${entries.length} transactions`}>
        {ticks.map((t) => (
          <g key={t}>
            <line className={t === budget ? "spend__budget" : "spend__grid"} x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} />
            <text className="spend__axis" x={PAD.left - 8} y={y(t) + 4} textAnchor="end">
              {compact(t)}
            </text>
          </g>
        ))}
        <text className="spend__budget-label" x={W - PAD.right} y={y(budget) - 6} textAnchor="end">
          Budget {money(budget)}
        </text>
        <path className="spend__area" d={area} />
        <path className="spend__line" d={line} />
        {hover !== null && <line className="spend__cross" x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={y(0)} />}
        {totals.slice(1).map((v, i) => (
          <circle key={i} className={`spend__dot${hover === i + 1 ? " is-active" : ""}`} cx={x(i + 1)} cy={y(v)} r={hover === i + 1 ? 5 : 3.5} />
        ))}
        <text className="spend__axis" x={x(0)} y={H - 8} textAnchor="start">
          Start
        </text>
        <text className="spend__axis" x={x(totals.length - 1)} y={H - 8} textAnchor="end">
          Entry {entries.length}
        </text>
      </svg>
      {entry && hover !== null && (
        <div className="spend__tip" style={{ left: `${(x(hover) / W) * 100}%`, top: `${(y(totals[hover]) / H) * 100}%` }}>
          <span className="spend__tip-note">{entry.note}</span>
          <span>
            {signedMoney(entry.amount)} <span className="muted">then {money(totals[hover])} spent</span>
          </span>
        </div>
      )}
    </div>
  );
}
