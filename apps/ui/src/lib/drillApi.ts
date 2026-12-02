/**
 * Figure-to-rows and paged drill-through. Own fetchers so lib/api.ts stays
 * untouched. Shapes match lane 10 (dms#852, head 55eebb11).
 *
 * Request (flag on): { token, figure_ref, offset, limit }
 * The client never sends filter.
 * Response extra fields (flag on): total, columns, label_columns, permalink_token
 */

export const DRILL_PAGE_SIZE = 25;

/** Lane 10: one figure's drill. filter stays on the envelope; never POSTed. */
export type FigureDrillEntry = {
  figure_ref: string;
  token: string;
  row_count?: number;
};

/** Lane 10: one refusal evidence sentence. A count only, never a row value. */
export type RefusalEvidence = {
  code?: string;
  label: string;
  numerator?: number;
  denominator?: number;
  source_table?: string;
  source_column?: string;
};

/** Lane 10 ID-LABEL-01: declared label column beside an id this page shows. */
export type LabelColumn = {
  column: string;
  label: string;
  relation?: string;
};

export type DrillPage = {
  rows: Record<string, unknown>[];
  /** Present only when the API sent it. Never inferred from this page's rows. */
  total?: number;
  offset: number;
  limit: number;
  columns?: string[];
  label_columns?: LabelColumn[];
  permalink_token?: string;
};

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export type DrillPageRequest = {
  token: string;
  figure_ref?: string;
  offset?: number;
  limit?: number;
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asFinite(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function asText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** Parse figure_drill. Unknown rows are dropped, never invented. */
export function readFigureDrill(env: { figure_drill?: unknown }): FigureDrillEntry[] {
  const raw = env.figure_drill;
  if (!Array.isArray(raw)) return [];
  const out: FigureDrillEntry[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    const row = asRecord(item);
    if (!row) continue;
    const figure_ref = asText(row.figure_ref);
    const token = asText(row.token);
    if (!figure_ref || !token || seen.has(figure_ref)) continue;
    seen.add(figure_ref);
    const entry: FigureDrillEntry = { figure_ref, token };
    const row_count = asFinite(row.row_count);
    if (row_count !== undefined) entry.row_count = row_count;
    out.push(entry);
  }
  return out;
}

export function figureDrillForValue(
  drills: readonly FigureDrillEntry[],
  value: { id: string; label?: string },
): FigureDrillEntry | null {
  const id = value.id.trim();
  const label = (value.label ?? "").trim();
  return (
    drills.find((row) => row.figure_ref === id) ??
    (label ? drills.find((row) => row.figure_ref === label) : undefined) ??
    null
  );
}

/** `qty:warehouse_id=1` -> ["qty", "warehouse_id=1"]. Exact tokens, not substrings. */
function figureRefTokens(ref: string): string[] {
  return ref.split(/[:|,;\s]+/).filter(Boolean);
}

export function figureDrillForPoint(
  drills: readonly FigureDrillEntry[],
  row: Record<string, unknown> | undefined,
): FigureDrillEntry | null {
  if (!row) return null;
  for (const [key, value] of Object.entries(row)) {
    const needle = `${key}=${String(value)}`;
    const hit = drills.find((entry) => {
      if (entry.figure_ref === needle) return true;
      return figureRefTokens(entry.figure_ref).includes(needle);
    });
    if (hit) return hit;
  }
  return null;
}

/** Parse refusal_evidence. Missing counts stay missing. */
export function readRefusalEvidence(env: { refusal_evidence?: unknown }): RefusalEvidence[] {
  const raw = env.refusal_evidence;
  if (!Array.isArray(raw)) return [];
  const out: RefusalEvidence[] = [];
  for (const item of raw) {
    const row = asRecord(item);
    if (!row) continue;
    const label = asText(row.label);
    if (!label) continue;
    const entry: RefusalEvidence = { label };
    const code = asText(row.code);
    if (code) entry.code = code;
    const numerator = asFinite(row.numerator);
    const denominator = asFinite(row.denominator);
    if (numerator !== undefined) entry.numerator = numerator;
    if (denominator !== undefined) entry.denominator = denominator;
    const source_table = asText(row.source_table);
    if (source_table) entry.source_table = source_table;
    const source_column = asText(row.source_column);
    if (source_column) entry.source_column = source_column;
    out.push(entry);
  }
  return out;
}

function formatCount(n: number): string {
  return n.toLocaleString("en-US");
}

/**
 * Render only fields the API sent. Lane 10's label is often already
 * "N of M rows ...". Do not invent a clause or a count.
 */
export function formatRefusalEvidence(item: RefusalEvidence): string {
  const label = item.label.trim();
  const n = item.numerator;
  const d = item.denominator;
  if (typeof n === "number" && typeof d === "number") {
    const nText = formatCount(n);
    const dText = formatCount(d);
    if (label.includes(nText) && (label.includes(dText) || label.includes(String(d)))) {
      return label;
    }
    if (label) return `${nText} of ${dText} ${label}`;
    return `${nText} of ${dText}`;
  }
  return label;
}

function asStringList(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const names = value.map((item) => asText(item)).filter(Boolean);
  return names.length ? names : undefined;
}

function asLabelColumns(value: unknown): LabelColumn[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const out: LabelColumn[] = [];
  for (const item of value) {
    const row = asRecord(item);
    if (!row) continue;
    const column = asText(row.column);
    const label = asText(row.label);
    if (!column || !label) continue;
    const relation = asText(row.relation);
    out.push(relation ? { column, label, relation } : { column, label });
  }
  return out.length ? out : undefined;
}

function asRows(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) return [];
  return value.filter((row): row is Record<string, unknown> => !!asRecord(row));
}

/** Accept a paged body or today's `{ rows }` body. */
export function parseDrillPage(body: unknown, requested: DrillPageRequest): DrillPage | null {
  const row = asRecord(body);
  if (!row) return null;
  const rows = asRows(row.rows);
  const limit = asFinite(row.limit) ?? requested.limit ?? (rows.length || DRILL_PAGE_SIZE);
  const offset = asFinite(row.offset) ?? requested.offset ?? 0;
  const parsed: DrillPage = {
    rows,
    offset: offset >= 0 ? offset : 0,
    limit: limit >= 1 ? limit : DRILL_PAGE_SIZE,
  };
  const total = asFinite(row.total) ?? asFinite(row.total_count);
  if (total !== undefined && total >= 0) parsed.total = total;
  const columns = asStringList(row.columns);
  if (columns) parsed.columns = columns;
  const labels = asLabelColumns(row.label_columns);
  if (labels) parsed.label_columns = labels;
  const permalink = asText(row.permalink_token);
  if (permalink) parsed.permalink_token = permalink;
  return parsed;
}

export function cellDisplay(
  row: Record<string, unknown>,
  column: string,
  labelColumns?: LabelColumn[],
): unknown {
  const mapped = labelColumns?.find((item) => item.column === column);
  if (mapped && row[mapped.label] != null && row[mapped.label] !== "") {
    return row[mapped.label];
  }
  return row[column];
}

export function headerLabel(column: string, labelColumns?: LabelColumn[]): string {
  const mapped = labelColumns?.find((item) => item.column === column);
  return mapped?.label || column;
}

export async function fetchFigureRows(
  req: DrillPageRequest,
  fetchImpl: FetchLike = fetch,
): Promise<DrillPage | null> {
  const offset = req.offset && req.offset >= 0 ? req.offset : 0;
  const limit = req.limit && req.limit >= 1 ? req.limit : DRILL_PAGE_SIZE;
  const body: Record<string, unknown> = { token: req.token, offset, limit };
  const figure_ref = asText(req.figure_ref);
  if (figure_ref) body.figure_ref = figure_ref;
  const res = await fetchImpl("/api/v1/chat/drillthrough", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) return null;
  let parsed: unknown = null;
  try {
    parsed = await res.json();
  } catch {
    return null;
  }
  return parseDrillPage(parsed, { token: req.token, figure_ref, offset, limit });
}
