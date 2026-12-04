// Shared portfolio data for every screen: trips, status, the current plan and
// the inventory catalog. After any action, call refresh() and every screen
// re-renders from the same fresh data.
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api } from "../api/client";
import type { EventInfo, InventoryItem, Plan, Status, Trip, TripVerdict } from "../api/types";

interface Data {
  trips: Trip[];
  status: Status | null;
  plan: Plan | null;
  catalog: Record<string, InventoryItem>;
}

export interface Portfolio extends Data {
  loading: boolean; // first load, nothing to show yet
  refreshing: boolean; // reloading in the background, old data still shown
  error: string | null;
  version: number; // increases after every successful refresh
  refresh: () => Promise<void>;
  tripById: Record<string, Trip>;
  verdictByTrip: Record<string, TripVerdict>;
  eventByKey: Record<string, EventInfo>;
}

const PortfolioContext = createContext<Portfolio | null>(null);

const byKey = <T,>(items: T[], key: (item: T) => string) =>
  Object.fromEntries(items.map((i) => [key(i), i])) as Record<string, T>;

export function PortfolioProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<Data>({ trips: [], status: null, plan: null, catalog: {} });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      // Four independent reads, fetched in parallel.
      const [trips, status, plan, catalog] = await Promise.all([
        api.trips(),
        api.status(),
        api.plan(),
        api.catalog(),
      ]);
      setData({ trips, status, plan, catalog: byKey(catalog, (i) => i.id) });
      setError(null);
      setVersion((v) => v + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const value = useMemo<Portfolio>(
    () => ({
      ...data,
      loading,
      refreshing,
      error,
      version,
      refresh,
      tripById: byKey(data.trips, (t) => t.id),
      verdictByTrip: byKey(data.plan?.trips ?? [], (v) => v.trip_id),
      eventByKey: byKey(data.status?.events ?? [], (e) => e.key),
    }),
    [data, loading, refreshing, error, version, refresh],
  );

  return <PortfolioContext.Provider value={value}>{children}</PortfolioContext.Provider>;
}

export function usePortfolio(): Portfolio {
  const ctx = useContext(PortfolioContext);
  if (!ctx) throw new Error("usePortfolio must be used inside <PortfolioProvider>");
  return ctx;
}
