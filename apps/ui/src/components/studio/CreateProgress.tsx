import { useEffect, useState } from "react";

export type CreateTick = {
  step: string;
  label: string;
  status: string;
  t_ms: number;
};

type Props = {
  label: string;
  ticks: CreateTick[];
};

/**
 * Live Create steps. Reuses the Ask ladder breath. Elapsed seconds tick
 * on the open step.
 */
export function CreateProgress({ label, ticks }: Props) {
  const [clock, setClock] = useState(0);
  const rows = ticks.length
    ? ticks
    : [{ step: "generate", label, status: "started", t_ms: 0 }];
  const last = rows[rows.length - 1];
  const open = last.status === "started";
  useEffect(() => {
    if (!open) return;
    setClock(0);
    const id = window.setInterval(() => setClock((n) => n + 1), 1000);
    return () => window.clearInterval(id);
  }, [open, last.step, last.label]);

  return (
    <div data-testid="create-progress" className="create-progress">
      <p className="create-progress-kicker">Create progress</p>
      <ol className="create-progress-list">
        {rows.map((event, index) => {
          const live = index === rows.length - 1 && event.status === "started";
          const seconds = Math.max(0, Math.floor(event.t_ms / 1000) + (live ? clock : 0));
          return (
            <li
              key={`${event.step}-${event.label}-${index}`}
              data-testid="create-tick"
              data-step={event.step}
              data-status={event.status}
              className="create-progress-row"
            >
              <span className="create-progress-label">
                {live ? (
                  <span data-testid="ask-breath" className="ask-breath create-progress-dot" />
                ) : (
                  <span className="create-progress-dot is-done" />
                )}
                {event.label}
              </span>
              <span className="create-progress-time">{seconds}s</span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
