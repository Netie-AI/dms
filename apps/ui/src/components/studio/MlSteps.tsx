/**
 * The steps of one modelling run, drawn from the run record the server writes.
 *
 * Nothing here guesses a stage or runs a timer: a step appears when the server has
 * written it, with the start, end and result the server stored. A reload reads the
 * same record and shows the same steps. A failed or refused step says which and why.
 */

export type MlStep = {
  name: string;
  status: "running" | "done" | "skipped" | "refused" | "failed" | string;
  started?: string | null;
  ended?: string | null;
  ms?: number | null;
  result?: Record<string, unknown> | null;
};

const LABELS: Record<string, string> = {
  read_history: "Read the history",
  read_dates: "Read the table's own first and last date",
  clean: "Check every month",
  split: "Set the last months aside to test it",
  "fit:same_month_last_year": "Simple guess: same month last year",
  "fit:last_month_value": "Simple guess: last month's value",
  "fit:trend_line": "Fit a straight trend line",
  "fit:trend_and_season": "Fit a trend plus month of year",
  test: "Test on the months set aside",
  pick: "Pick the model that was least off",
  forecast: "Forecast",
};

/** How the test step names each model it scored. */
const MODEL_SAY: Record<string, string> = {
  same_month_last_year: "same month last year",
  last_month_value: "last month's value",
  trend_line: "straight trend line",
  trend_and_season: "trend plus month of year",
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** ``2025-01`` (or a date in January 2025) as a person reads it: ``Jan 2025``. Else as given. */
export function monthLabel(value: unknown): string {
  const text = String(value ?? "");
  const m = /^(\d{4})-(\d{2})/.exec(text);
  if (!m) return text;
  const n = Number(m[2]);
  return n >= 1 && n <= 12 ? `${MONTHS[n - 1]} ${m[1]}` : text;
}

/** Two months as a span: ``Oct to Dec 2024``, or ``Nov 2024 to Jan 2025``. */
export function monthSpan(first: unknown, last: unknown): string {
  const a = monthLabel(first);
  const b = monthLabel(last);
  if (!a || !b) return a || b;
  if (a === b) return a;
  const [am, ay] = a.split(" ");
  const [, by] = b.split(" ");
  return ay && ay === by ? `${am} to ${b}` : `${a} to ${b}`;
}

const STATUS: Record<string, string> = {
  running: "running",
  done: "done",
  skipped: "skipped",
  refused: "stopped",
  failed: "failed",
};

export function stepLabel(name: string): string {
  return LABELS[name] ?? name.replace(/[_:]/g, " ");
}

function seconds(step: MlStep): string {
  if (typeof step.ms !== "number" || !Number.isFinite(step.ms)) return "";
  return step.ms < 1000 ? `${Math.round(step.ms)} ms` : `${(step.ms / 1000).toFixed(1)} s`;
}

function plain(value: unknown): string {
  if (value == null) return "";
  if (Array.isArray(value)) return value.map(plain).join(", ");
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .map(([k, v]) => `${k.replace(/_/g, " ")} ${plain(v)}`)
      .join(", ");
  }
  return String(value);
}

/** One line of what the step found, from its stored result. */
export function stepResult(step: MlStep): string {
  const r = step.result ?? {};
  if (step.status === "running") return "";
  if (step.status === "refused" || step.status === "failed") {
    return `Reason: ${String(r.reason ?? "not recorded").replace(/_/g, " ")}`;
  }
  if (step.status === "skipped") return `Skipped: ${plain(r.why)}`;
  switch (step.name) {
    case "read_history":
      return `${plain(r.rows_read)} rows read`;
    case "read_dates":
      return r.first_day && r.last_day
        ? `${plain(r.first_day)} to ${plain(r.last_day)} in ${plain(r.column)}`
        : `${plain(r.column)} holds months, not days`;
    case "clean": {
      const parts = (r.part_months as { month?: string; used?: boolean }[] | undefined) ?? [];
      const said = parts
        .map((p) =>
          p.used
            ? `, ${monthLabel(p.month)} may be a part month (used)`
            : `, part month ${monthLabel(p.month)} left out`,
        )
        .join("");
      const n = Number(r.full_months);
      return `${plain(r.full_months)} full ${n === 1 ? "month" : "months"}, ${monthSpan(r.first, r.last)}${said}`;
    }
    case "split":
      return `learns from ${plain(r.training_months)} months, tested on ${monthSpan(r.held_out_first, r.held_out_last)}`;
    case "test": {
      const misses = (r.average_miss as Record<string, unknown> | undefined) ?? {};
      const said = Object.entries(misses).map(([name, miss]) => `${MODEL_SAY[name] ?? name.replace(/_/g, " ")} ${plain(miss)}`);
      return `how far off, on average: ${said.join(", ")}`;
    }
    case "pick":
      return plain(r.why);
    case "forecast":
      return `months ${((r.months as unknown[] | undefined) ?? []).map(monthLabel).join(", ")}`;
    default:
      if (step.name.startsWith("fit:")) return `learned from ${plain(r.training_months)} months`;
      return plain(r);
  }
}

export function MlSteps({ steps, open }: { steps: MlStep[]; open: boolean }) {
  return (
    <div data-testid="ml-steps" className="mt-3">
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
        Steps, as the server ran them
      </p>
      {steps.length === 0 ? (
        <p className="mt-1 text-sm text-[var(--color-ink-muted)]" aria-live="polite">
          {open ? "Waiting for the server to start the first step." : "No step was recorded."}
        </p>
      ) : (
        <ol className="mt-1 grid gap-1" aria-live="polite">
          {steps.map((step, i) => (
            <li
              key={`${step.name}-${i}`}
              data-testid="ml-step"
              data-step={step.name}
              data-status={step.status}
              className="grid grid-cols-[auto_1fr_auto] items-baseline gap-2 text-sm max-sm:grid-cols-[auto_1fr]"
            >
              <span
                className={`min-w-16 font-medium ${
                  step.status === "failed" || step.status === "refused"
                    ? "text-[var(--color-danger)]"
                    : step.status === "running"
                      ? "text-[var(--color-accent)]"
                      : "text-[var(--color-ink-muted)]"
                }`}
              >
                {STATUS[step.status] ?? step.status}
              </span>
              <span className="min-w-0 break-words text-[var(--color-ink)]">
                {stepLabel(step.name)}
                {stepResult(step) ? (
                  <span className="text-[var(--color-ink-muted)]"> — {stepResult(step)}</span>
                ) : null}
              </span>
              <span className="tabular-nums text-xs text-[var(--color-ink-muted)] max-sm:col-start-2">
                {seconds(step)}
              </span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
