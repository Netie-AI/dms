import { type FigureDrillEntry } from "@/lib/drillApi";

type Value = {
  id: string;
  value: number;
  label: string;
};

type Props = {
  values: Value[];
  drills: readonly FigureDrillEntry[];
  onFigure: (entry: FigureDrillEntry) => void;
};

function formatValue(n: number): string {
  return new Intl.NumberFormat("en-MY", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(n);
}

function drillForValue(drills: readonly FigureDrillEntry[], value: Value): FigureDrillEntry | null {
  return (
    drills.find((row) => row.figure_ref === value.id) ??
    drills.find((row) => row.figure_ref === value.label) ??
    null
  );
}

/** Grafana inspector Data tab (pattern only). Each figure with a drill is a button. */
export function ProofDataTab({ values, drills, onFigure }: Props) {
  if (!values.length && !drills.length) {
    return (
      <p data-testid="proof-data-empty" className="text-sm text-[var(--color-ink-muted)]">
        No figures on this answer.
      </p>
    );
  }
  const leftover = drills.filter(
    (drill) => !values.some((value) => drillForValue([drill], value)),
  );
  return (
    <ul data-testid="proof-data-tab" className="space-y-2">
      {values.map((value) => {
        const drill = drillForValue(drills, value);
        const text = `${value.label}: ${formatValue(value.value)}`;
        if (!drill) {
          return (
            <li key={value.id} className="text-sm text-[var(--color-ink)]">
              {text}
            </li>
          );
        }
        return (
          <li key={value.id}>
            <button
              type="button"
              data-testid="figure-drill"
              data-figure-ref={drill.figure_ref}
              data-proof-data="true"
              onClick={() => onFigure(drill)}
              className="min-h-11 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-left text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)]"
            >
              {text}
            </button>
          </li>
        );
      })}
      {leftover.map((drill) => (
        <li key={drill.figure_ref}>
          <button
            type="button"
            data-testid="figure-drill"
            data-figure-ref={drill.figure_ref}
            data-proof-data="true"
            onClick={() => onFigure(drill)}
            className="min-h-11 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-left text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)]"
          >
            {drill.figure_ref}
            {typeof drill.row_count === "number" ? ` (${drill.row_count})` : ""}
          </button>
        </li>
      ))}
    </ul>
  );
}
