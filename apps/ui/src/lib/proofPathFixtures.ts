/**
 * Lane 10 (dms#852) fixture shapes for proof-path UI tests.
 * figure_drill / refusal_evidence / paged drillthrough as published in that PR.
 */

import type { AskStageEvent } from "@/components/studio/AskStages";
import {
  DRILL_PAGE_SIZE,
  type DrillPage,
  type FigureDrillEntry,
  type RefusalEvidence,
} from "./drillApi";

export const FAKE_FIGURE_DRILL: FigureDrillEntry[] = [
  { figure_ref: "v_spend", token: "dt_fig_spend", row_count: 40 },
];

export const FAKE_REFUSAL_EVIDENCE: RefusalEvidence[] = [
  {
    code: "missing_key",
    label: "596 of 7,433 rows point at a missing location",
    numerator: 596,
    denominator: 7433,
    source_table: "stock",
    source_column: "location_id",
  },
];

export const FAKE_ASK_STAGES: AskStageEvent[] = [
  { stage: "understand", t_ms: 20, status: "done" },
  { stage: "retrieve", t_ms: 80, status: "done" },
  { stage: "write", t_ms: 140, status: "done" },
  { stage: "validate", t_ms: 180, status: "done" },
  { stage: "run", t_ms: 240, status: "done" },
  { stage: "check", t_ms: 280, status: "done" },
];

function fakeRow(i: number): Record<string, unknown> {
  return {
    location_id: `L${i + 1}`,
    name: `Site ${i + 1}`,
    amount: (i + 1) * 10,
  };
}

/** 40 rows so offset 25 is a second page at limit 25. */
export const FAKE_DRILL_ROWS: Record<string, unknown>[] = Array.from({ length: 40 }, (_, i) =>
  fakeRow(i),
);

export function fakeDrillPage(offset: number, limit = DRILL_PAGE_SIZE): DrillPage {
  return {
    rows: FAKE_DRILL_ROWS.slice(offset, offset + limit),
    total: FAKE_DRILL_ROWS.length,
    offset,
    limit,
    columns: ["location_id", "amount"],
    label_columns: [{ column: "location_id", label: "name", relation: "locations" }],
    permalink_token: `dth1.fake_dt_fig_spend.${offset}`,
  };
}
