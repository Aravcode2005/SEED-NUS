// A short burst of Google-coloured confetti, used to celebrate a verified
// booking or change. Pure DOM + CSS (see .confetti in expressive.css), removed
// after it falls; skipped entirely when the user prefers reduced motion.
import { useEffect, useState } from "react";

const COLORS = ["#4285f4", "#ea4335", "#fbbc04", "#34a853"];

interface Bit {
  id: number;
  left: number;
  color: string;
  dx: number;
  rot: number;
  dur: number;
  delay: number;
  dot: boolean;
}

export function Confetti({ burst }: { burst: number }) {
  const [bits, setBits] = useState<Bit[]>([]);

  useEffect(() => {
    if (!burst) return;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    const made = Array.from({ length: 70 }, (_, i) => ({
      id: burst * 1000 + i,
      left: Math.random() * 100,
      color: COLORS[i % COLORS.length],
      dx: (Math.random() - 0.5) * 240,
      rot: 360 + Math.random() * 720,
      dur: 1.3 + Math.random() * 1.1,
      delay: Math.random() * 0.25,
      dot: i % 3 === 0,
    }));
    setBits(made);
    const t = window.setTimeout(() => setBits([]), 2800);
    return () => window.clearTimeout(t);
  }, [burst]);

  if (!bits.length) return null;
  return (
    <div className="confetti" aria-hidden="true">
      {bits.map((b) => (
        <span
          key={b.id}
          className={`confetti__bit${b.dot ? " confetti__bit--dot" : ""}`}
          style={{
            left: `${b.left}%`,
            background: b.color,
            animationDelay: `${b.delay}s`,
            ["--dx" as string]: `${b.dx}px`,
            ["--rot" as string]: `${b.rot}deg`,
            ["--dur" as string]: `${b.dur}s`,
          }}
        />
      ))}
    </div>
  );
}
