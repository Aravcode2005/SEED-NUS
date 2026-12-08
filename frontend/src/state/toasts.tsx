// Short, self-dismissing messages ("Booked and verified"). Screen readers
// announce them because the region is aria-live.
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { Confetti } from "../components/Confetti";
import { Icon } from "../components/Icon";

type ToastTone = "success" | "error" | "info";
interface Toast {
  id: number;
  message: string;
  tone: ToastTone;
}

const ToastContext = createContext<((message: string, tone?: ToastTone) => void) | null>(null);

let nextId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [burst, setBurst] = useState(0); // every success celebrates

  const show = useCallback((message: string, tone: ToastTone = "info") => {
    const id = nextId++;
    setToasts((list) => [...list.slice(-2), { id, message, tone }]);
    if (tone === "success") setBurst((b) => b + 1);
    window.setTimeout(() => setToasts((list) => list.filter((t) => t.id !== id)), tone === "error" ? 6000 : 4000);
  }, []);

  return (
    <ToastContext.Provider value={show}>
      {children}
      <Confetti burst={burst} />
      <div className="toasts" aria-live="polite" role="status">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast--${t.tone}`}>
            <Icon name={t.tone === "success" ? "check" : t.tone === "error" ? "alert" : "info"} size={18} />
            <span>{t.message}</span>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used inside <ToastProvider>");
  return ctx;
}
