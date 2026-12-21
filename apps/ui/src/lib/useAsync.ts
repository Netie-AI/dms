import { useCallback, useEffect, useRef, useState } from "react";

export type AsyncState<T> = {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
};

/**
 * One fetch, three states, and a reload button — the shape every reference page
 * on this product needs. Deliberately not TanStack Query: these pages read small
 * documents on mount. Last-good rows stay on screen while a reload of the same
 * resource is in flight, and across a route remount; a new identity still drops
 * the previous Space's payload.
 */
const lastAsync = new Map<string, unknown>();

function asyncKey(deps: unknown[]): string {
  try {
    return JSON.stringify(deps);
  } catch {
    return "";
  }
}

export function useAsync<T>(
  fn: (signal: AbortSignal) => Promise<T>,
  deps: unknown[] = [],
): AsyncState<T> {
  const key = asyncKey(deps);
  const [data, setData] = useState<T | null>(() => (lastAsync.get(key) as T) ?? null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(() => !lastAsync.has(key));
  const [nonce, setNonce] = useState(0);

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(fn, deps);
  const prevRun = useRef(run);
  const keyRef = useRef(key);
  keyRef.current = key;

  useEffect(() => {
    const identityChanged = prevRun.current !== run;
    prevRun.current = run;
    const ctrl = new AbortController();
    // Drop the prior payload only when the resource identity changed (a Space
    // switch). Reuse that identity's last good rows if we have them.
    if (identityChanged) {
      const cached = lastAsync.get(keyRef.current) as T | undefined;
      setData(cached ?? null);
    }
    setLoading(true);
    setError(null);
    run(ctrl.signal)
      .then((value) => {
        if (!ctrl.signal.aborted) {
          lastAsync.set(keyRef.current, value);
          setData(value);
        }
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        // Leave data for a retry overlay. Callers must not render it as current
        // while error is set (AsyncBoundary hides children on error).
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [run, nonce]);

  return { data, error, loading, reload: () => setNonce((n) => n + 1) };
}
