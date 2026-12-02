import type { ReactNode } from "react";
import {
  figureDrillForValue,
  type FigureDrillEntry,
} from "@/lib/drillApi";

type Value = {
  id: string;
  value: number;
  label?: string;
};

type Props = {
  text: string;
  values: Value[];
  drills: readonly FigureDrillEntry[];
  onFigure: (entry: FigureDrillEntry) => void;
  onFallback: (id: string) => void;
};

/**
 * Same tokenize-by-value as Chat answer text. A figure with a figure_drill
 * entry is a button that opens that figure's rows. No regex over prose.
 */
export function FigureText({ text, values, drills, onFigure, onFallback }: Props) {
  const parts: ReactNode[] = [];
  let remaining = text;
  const sorted = [...values].sort((a, b) => String(b.value).length - String(a.value).length);

  for (const v of sorted) {
    const formatted = new Intl.NumberFormat("en-MY", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(v.value);
    const candidates = [`RM ${formatted}`, formatted, String(v.value)];
    let hit: string | null = null;
    let idx = -1;
    for (const c of candidates) {
      const i = remaining.indexOf(c);
      if (i >= 0) {
        hit = c;
        idx = i;
        break;
      }
    }
    if (hit == null || idx < 0) continue;
    if (idx > 0) parts.push(remaining.slice(0, idx));
    const drill = figureDrillForValue(drills, v);
    parts.push(
      <button
        key={v.id}
        type="button"
        data-testid={drill ? "figure-drill" : "figure-value"}
        data-value-id={v.id}
        data-figure-ref={drill?.figure_ref}
        onClick={() => {
          if (drill) onFigure(drill);
          else onFallback(v.id);
        }}
        className="tap-pad mx-0.5 inline min-h-11 border-b-2 border-[var(--color-accent)] font-semibold text-[var(--color-accent)] hover:bg-[var(--color-accent-soft)]"
      >
        {hit}
      </button>,
    );
    remaining = remaining.slice(idx + hit.length);
  }
  if (remaining) parts.push(remaining);
  return <>{parts}</>;
}
