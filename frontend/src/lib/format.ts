const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });

export const money = (n: number) => inr.format(Math.round(n));

/** +₹500 / −₹500 (true minus sign, reads better than a hyphen). */
export const signedMoney = (n: number) => (n > 0 ? "+" : n < 0 ? "−" : "") + inr.format(Math.abs(Math.round(n)));

/** Parse "2026-12-10" as a local date (new Date("2026-12-10") would use UTC). */
export function parseDate(iso: string): Date {
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return new Date(y, m - 1, d);
}

export const shortDate = (iso: string) =>
  parseDate(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

export function dateRange(start: string, end: string): string {
  const a = parseDate(start);
  const b = parseDate(end);
  if (a.getMonth() === b.getMonth() && a.getFullYear() === b.getFullYear()) {
    return `${a.getDate()}–${b.getDate()} ${b.toLocaleDateString("en-IN", { month: "short" })}`;
  }
  return `${shortDate(start)} – ${shortDate(end)}`;
}

export const dayCount = (start: string, end: string) =>
  Math.round((parseDate(end).getTime() - parseDate(start).getTime()) / 86_400_000) + 1;

export const pct = (p: number) => `${Math.round(p * 100)}%`;

export const cityCode = (city: string) => city.slice(0, 3).toUpperCase();

/** SQLite's datetime('now') is UTC without a zone marker: "2026-12-02 18:21:05". */
export function timestamp(ts: string): string {
  const d = new Date(ts.replace(" ", "T") + "Z");
  if (Number.isNaN(d.getTime())) return ts;
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

export const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;

/** "A", "A and B", "A, B and C" */
export function joinNames(names: string[]): string {
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
