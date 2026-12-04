import { useState } from "react";
import { api } from "../api/client";
import { navigate } from "../lib/router";
import { usePortfolio } from "../state/portfolio";
import { useToast } from "../state/toasts";
import { Sheet } from "./Sheet";
import { Button } from "./ui";

export function ResetSheet({ onClose }: { onClose: () => void }) {
  const { refresh } = usePortfolio();
  const toast = useToast();
  const [working, setWorking] = useState(false);

  async function reset() {
    setWorking(true);
    try {
      await api.resetDemo();
      await refresh();
      toast("Demo data restored", "success");
      onClose();
      navigate({ name: "home" });
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
      setWorking(false);
    }
  }

  return (
    <Sheet
      title="Reset demo data?"
      onClose={onClose}
      locked={working}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={working}>
            Keep my data
          </Button>
          <Button variant="danger" onClick={reset} loading={working}>
            Reset demo data
          </Button>
        </>
      }
    >
      <p>
        This puts back the three demo trips and the ₹30,000 budget, and erases every booking, ledger entry and approval in this database. It can't be undone.
      </p>
    </Sheet>
  );
}
