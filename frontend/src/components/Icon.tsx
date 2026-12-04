// Inline SVG icons drawn for this project (24x24 grid, 1.8px strokes).
// Inline SVG means no icon font download and the icon takes the text colour.
const PATHS = {
  home: "M4 10.5 12 4l8 6.5V19a1 1 0 0 1-1 1h-4.5v-5.5h-5V20H5a1 1 0 0 1-1-1z",
  trips: "M3 9.5h18v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5zM8 9.5V6.5A1.5 1.5 0 0 1 9.5 5h5A1.5 1.5 0 0 1 16 6.5v3M3 14h18",
  decide: "M12 4v16M7 20h10M5 7h14M5 7l-3 6.5a3.2 3.2 0 0 0 6 0zM19 7l-3 6.5a3.2 3.2 0 0 0 6 0z",
  money: "M4 7.5A1.5 1.5 0 0 1 5.5 6H19v3.5M4 7.5v10A1.5 1.5 0 0 0 5.5 19H20V9.5H5.5A1.5 1.5 0 0 1 4 8M16.5 14.3h.01",
  assistant: "M12 3.5c.6 4.4 3.6 7.4 8 8-4.4.6-7.4 3.6-8 8-.6-4.4-3.6-7.4-8-8 4.4-.6 7.4-3.6 8-8z",
  bell: "M6.5 9.5a5.5 5.5 0 1 1 11 0c0 5.5 2.5 7.5 2.5 7.5H4s2.5-2 2.5-7.5M10 20.5h4",
  refresh: "M20 12a8 8 0 1 1-2.6-5.9L20 8.5M20 4v4.5h-4.5",
  check: "M5 12.5l4.5 4.5L19 7.5",
  x: "M6.5 6.5l11 11M17.5 6.5l-11 11",
  clock: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 7.5V12l3 2",
  alert: "M12 4 21 19.5H3zM12 10v4M12 17h.01",
  info: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 11v5M12 8h.01",
  shield: "M12 3.5 19 6v5.5c0 4.5-3 7.6-7 9-4-1.4-7-4.5-7-9V6z",
  plus: "M12 5v14M5 12h14",
  swap: "M7 8h12.5l-3-3M17 16H4.5l3 3",
  back: "M15 5.5 8.5 12l6.5 6.5",
  chevron: "M9 5.5l6.5 6.5L9 18.5",
  send: "M4.5 12 20 4.5 15.5 20l-3.2-6.3z",
  flight: "M21 4 3.5 11l6 2.5L12 19.5zM9.5 13.5 21 4",
  train: "M7 3.5h10a2 2 0 0 1 2 2V14a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3V5.5a2 2 0 0 1 2-2zM5 10.5h14M8.5 20.5l2-3.5M15.5 20.5l-2-3.5M9 14h.01M15 14h.01",
  hotel: "M3.5 18.5v-12M3.5 15h17v3.5M20.5 15v-2.5a3 3 0 0 0-3-3h-6.5V15M7.3 12.6a1.4 1.4 0 1 0 0-.01",
  calendar: "M4.5 6.5h15v13h-15zM4.5 10.5h15M8.5 3.5v4M15.5 3.5v4",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 20, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={name === "assistant" ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth={name === "assistant" ? 0 : 1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}

export function kindIcon(kind: string): IconName {
  return kind === "train" ? "train" : kind === "hotel" ? "hotel" : "flight";
}
