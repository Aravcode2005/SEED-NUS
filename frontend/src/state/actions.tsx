// Every action that changes data goes through here, so the rules live in one
// place:
//   * money actions are always two steps: request (nothing charged) and then
//     the approval sheet, where only the traveller's tap can approve;
//   * after every change the shared portfolio data is refreshed.
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { api } from "../api/client";
import type { Authorization, EventStatus, InventoryItem, PendingApproval, PlanAfterEvent } from "../api/types";
import { ApprovalSheet } from "../components/ApprovalSheet";
import { ChangesSheet } from "../components/ChangesSheet";
import { ModifySheet } from "../components/ModifySheet";
import { NewTripSheet } from "../components/NewTripSheet";
import { ResetSheet } from "../components/ResetSheet";
import { usePortfolio } from "./portfolio";
import { useToast } from "./toasts";

type OpenSheet =
  | { kind: "approval"; auth: Authorization }
  | { kind: "modify"; bookingId: string; item: InventoryItem; pricePaid: number }
  | { kind: "newTrip" }
  | { kind: "changes"; result: PlanAfterEvent }
  | { kind: "reset" }
  | null;

export interface Actions {
  /** Prepare a money action, then show it for approval. */
  review: (prepare: () => Promise<Authorization>) => Promise<void>;
  /** Re-open an action that is still waiting for approval. */
  reviewPending: (pending: PendingApproval) => void;
  openModify: (bookingId: string, item: InventoryItem, pricePaid: number) => void;
  openNewTrip: () => void;
  reportNews: (eventKey: string, status: EventStatus) => Promise<void>;
  askReset: () => void;
  busy: boolean;
}

const ActionsContext = createContext<Actions | null>(null);

export function ActionsProvider({ children }: { children: ReactNode }) {
  const { refresh } = usePortfolio();
  const toast = useToast();
  const [sheet, setSheet] = useState<OpenSheet>(null);
  const [busy, setBusy] = useState(false);
  const close = useCallback(() => setSheet(null), []);

  const review = useCallback(
    async (prepare: () => Promise<Authorization>) => {
      setBusy(true);
      try {
        const auth = await prepare();
        setSheet({ kind: "approval", auth });
      } catch (e) {
        toast(e instanceof Error ? e.message : String(e), "error");
      } finally {
        setBusy(false);
        void refresh(); // the request created a pending approval
      }
    },
    [refresh, toast],
  );

  const reportNews = useCallback(
    async (eventKey: string, status: EventStatus) => {
      setBusy(true);
      try {
        const result = await api.setEvent(eventKey, status);
        await refresh();
        setSheet({ kind: "changes", result });
      } catch (e) {
        toast(e instanceof Error ? e.message : String(e), "error");
      } finally {
        setBusy(false);
      }
    },
    [refresh, toast],
  );

  const actions = useMemo<Actions>(
    () => ({
      review,
      reviewPending: (p) =>
        setSheet({
          kind: "approval",
          auth: { authorization_token: p.token, action: p.action, summary: p.summary, amount: p.amount, next_step: "" },
        }),
      openModify: (bookingId, item, pricePaid) => setSheet({ kind: "modify", bookingId, item, pricePaid }),
      openNewTrip: () => setSheet({ kind: "newTrip" }),
      reportNews,
      askReset: () => setSheet({ kind: "reset" }),
      busy,
    }),
    [review, reportNews, busy],
  );

  return (
    <ActionsContext.Provider value={actions}>
      {children}
      {sheet?.kind === "approval" && <ApprovalSheet auth={sheet.auth} onClose={close} />}
      {sheet?.kind === "modify" && (
        <ModifySheet bookingId={sheet.bookingId} item={sheet.item} pricePaid={sheet.pricePaid} onClose={close} />
      )}
      {sheet?.kind === "newTrip" && <NewTripSheet onClose={close} />}
      {sheet?.kind === "changes" && <ChangesSheet result={sheet.result} onClose={close} />}
      {sheet?.kind === "reset" && <ResetSheet onClose={close} />}
    </ActionsContext.Provider>
  );
}

export function useActions(): Actions {
  const ctx = useContext(ActionsContext);
  if (!ctx) throw new Error("useActions must be used inside <ActionsProvider>");
  return ctx;
}
