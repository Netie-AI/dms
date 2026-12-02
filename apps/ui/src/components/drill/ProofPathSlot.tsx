import { useState } from "react";
import { FigureRowsView } from "./FigureRowsView";
import { ProofPanel } from "./ProofPanel";
import { PathView } from "@/components/path/PathView";
import { readAskStages } from "@/components/path/pathFromStages";
import type { AskStageEvent } from "@/components/studio/AskStages";
import { type FigureDrillEntry } from "@/lib/drillApi";

type Envelope = {
  values?: { id: string; value: number; label: string }[];
  sql_used?: string | null;
  rows?: Record<string, unknown>[] | null;
  contributing_sources?: { ref_id: string }[];
  figure_drill?: unknown;
  ask_stages?: unknown;
  stages?: unknown;
};

type Props = {
  envelope: Envelope;
  stages?: AskStageEvent[];
  onFigure?: (entry: FigureDrillEntry) => void;
};

/**
 * Slot for Chat / Studio: path, proof Data tab, and the figure rows overlay.
 * Lane 9 can render this with one line after it merges.
 */
export function ProofPathSlot({ envelope, stages, onFigure }: Props) {
  const [open, setOpen] = useState<FigureDrillEntry | null>(null);
  const events = stages && stages.length ? stages : readAskStages(envelope);
  function openFigure(entry: FigureDrillEntry) {
    setOpen(entry);
    onFigure?.(entry);
  }
  return (
    <>
      <PathView events={events} />
      <ProofPanel envelope={envelope} onFigure={openFigure} />
      {open ? <FigureRowsView entry={open} onClose={() => setOpen(null)} /> : null}
    </>
  );
}
