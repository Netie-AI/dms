import { useLocation } from "react-router-dom";
import { useApp } from "@/context/AppContext";

/** Bottom-right activity chip — ask / ingest / drill progress without blocking the page. */
export function ActivityToast() {
  const { asking, activity } = useApp();
  const { pathname } = useLocation();
  const label = activity?.label ?? (asking ? "Thinking…" : null);
  const progress = activity?.progress;
  if (!label) return null;
  // On Chat the ask already says what it does now on its own line (crew issue #13). A second
  // indicator there is the flicker the one line replaces; elsewhere the chip is the only sign.
  if (asking && pathname === "/") return null;

  return (
    <div
      className="pointer-events-none fixed bottom-4 right-4 z-50 min-w-[12rem] max-w-xs border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 shadow-[var(--shade-3)] max-lg:bottom-[calc(4.5rem+env(safe-area-inset-bottom))] max-lg:right-3"
      role="status"
      aria-live="polite"
    >
      <div className="flex items-center gap-2">
        <span
          data-testid="activity-breath"
          className="ask-breath inline-block h-2 w-2 shrink-0 rounded-full bg-[var(--color-fill)] motion-reduce:animate-none"
          aria-hidden
        />
        <p className="text-xs font-medium text-[var(--color-ink)]">{label}</p>
      </div>
      <div className="mt-2 h-1 overflow-hidden bg-[var(--color-paper-2)]">
        <div
          className={`h-full bg-[var(--color-fill)] transition-[width] duration-300 motion-reduce:transition-none ${
            progress == null ? "w-1/3 animate-pulse motion-reduce:animate-none" : ""
          }`}
          style={progress != null ? { width: `${Math.max(4, Math.min(100, progress))}%` } : undefined}
        />
      </div>
    </div>
  );
}
