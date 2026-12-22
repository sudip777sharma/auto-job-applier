import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

export function useData<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    if (!path) return;
    try { setData(await api.get<T>(path)); setError(null); } catch (e) { setError(String((e as Error).message)); }
  }, [path]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void reload(); }, [reload, ...deps]);
  return { data, error, reload };
}

export function usePoll<T>(path: string | null, ms: number, stop: (d: T) => boolean) {
  const [data, setData] = useState<T | null>(null);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const d = await api.get<T>(path);
        if (!alive) return;
        setData(d);
        if (!stop(d)) timer = window.setTimeout(tick, ms);
      } catch { if (alive) timer = window.setTimeout(tick, ms * 2); }
    };
    void tick();
    return () => { alive = false; window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, ms]);
  return data;
}
