import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

/** GET with loading/error state and a reload function. Pass null to skip. */
export function useApi<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const load = useCallback(async () => {
    if (!path) return;
    setLoading(true);
    setError(null);
    try {
      setData(await api<T>(path));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [path]);
  useEffect(() => {
    void load();
  }, [load]);
  return { data, error, loading, reload: load, setData };
}

export interface Location {
  id: string;
  kind: "branch" | "warehouse";
  code: string;
  name: string;
  is_active: boolean;
}

export function useLocations() {
  return useApi<Location[]>("/locations");
}
