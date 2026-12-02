/** Explain-inference v1. Absent or unreadable means the flag is off: render nothing new. */

export type ExplainOntologyHit = {
  kind: string;
  id: string;
  label: string;
};

export type ExplainAttempt = {
  n: number;
  by: string;
  role?: string;
  served_model?: string;
  sql?: string | null;
  gate?: string;
  result?: string;
  reason_code?: string;
  reason_text?: string;
  rows?: number | null;
};

export type ExplainStopped = {
  code: string;
  text: string;
};

export type ExplainNextOption = {
  id: string;
  label: string;
};

export type ExplainNext = {
  kind: string;
  options: ExplainNextOption[];
};

export type ExplainStage = {
  stage: string;
  status: string;
  t_ms?: number;
  detail?: string;
};

export type ExplainBlock = {
  version: 1;
  understood: string;
  ontology: ExplainOntologyHit[];
  tables: string[];
  attempts: ExplainAttempt[];
  row_count: number | null;
  stopped_because: ExplainStopped | null;
  missing: string[];
  next: ExplainNext | null;
  stages: ExplainStage[];
  redacted: string[];
};

export type ExplainFields = {
  explain?: unknown;
  clarify?: unknown;
};

function asText(value: unknown, max = 400): string {
  if (typeof value !== "string") return "";
  const text = value.trim();
  return text.length > max ? text.slice(0, max) : text;
}

function asInt(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asHit(value: unknown): ExplainOntologyHit | null {
  if (!value || typeof value !== "object") return null;
  const row = value as { kind?: unknown; id?: unknown; label?: unknown };
  const kind = asText(row.kind, 40);
  const id = asText(row.id, 80);
  const label = asText(row.label, 80);
  if (!kind || !id || !label) return null;
  return { kind, id, label };
}

function asAttempt(value: unknown): ExplainAttempt | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  const n = asInt(row.n);
  const by = asText(row.by, 40);
  if (n === null || n < 1 || !by) return null;
  const sql = typeof row.sql === "string" ? row.sql : row.sql === null ? null : undefined;
  const rows = row.rows === null ? null : asInt(row.rows);
  return {
    n,
    by,
    ...(asText(row.role, 40) ? { role: asText(row.role, 40) } : {}),
    ...(asText(row.served_model, 80) ? { served_model: asText(row.served_model, 80) } : {}),
    ...(sql !== undefined ? { sql } : {}),
    ...(asText(row.gate, 80) ? { gate: asText(row.gate, 80) } : {}),
    ...(asText(row.result, 40) ? { result: asText(row.result, 40) } : {}),
    ...(asText(row.reason_code, 120) ? { reason_code: asText(row.reason_code, 120) } : {}),
    ...(asText(row.reason_text, 400) ? { reason_text: asText(row.reason_text, 400) } : {}),
    ...(rows !== undefined ? { rows } : {}),
  };
}

function asOption(value: unknown): ExplainNextOption | null {
  if (!value || typeof value !== "object") return null;
  const row = value as { id?: unknown; label?: unknown };
  const id = asText(row.id, 80);
  const label = asText(row.label, 200);
  if (!id || !label) return null;
  return { id, label };
}

function asStage(value: unknown): ExplainStage | null {
  if (!value || typeof value !== "object") return null;
  const row = value as { stage?: unknown; status?: unknown; t_ms?: unknown; detail?: unknown };
  const stage = asText(row.stage, 40);
  const status = asText(row.status, 40);
  if (!stage || !status) return null;
  const t_ms = asInt(row.t_ms);
  const detail = asText(row.detail, 200);
  return {
    stage,
    status,
    ...(t_ms !== null ? { t_ms } : {}),
    ...(detail ? { detail } : {}),
  };
}

function asStopped(value: unknown): ExplainStopped | null {
  if (!value || typeof value !== "object") return null;
  const row = value as { code?: unknown; text?: unknown };
  const code = asText(row.code, 120);
  const text = asText(row.text, 400);
  if (!code && !text) return null;
  return { code, text };
}

function asStringList(value: unknown, maxItem = 200, maxItems = 12): string[] {
  if (!Array.isArray(value)) return [];
  const out: string[] = [];
  for (const item of value) {
    const text = asText(item, maxItem);
    if (text) out.push(text);
    if (out.length >= maxItems) break;
  }
  return out;
}

/** Typed explain block, or null when the flag is off / the payload is unreadable. */
export function parseExplain(value: unknown): ExplainBlock | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  if (row.version !== 1) return null;
  const understood = asText(row.understood, 400);
  if (!understood) return null;
  const ontology = Array.isArray(row.ontology)
    ? row.ontology.map(asHit).filter((hit): hit is ExplainOntologyHit => hit !== null)
    : [];
  const tables = asStringList(row.tables, 80, 16);
  const attempts = Array.isArray(row.attempts)
    ? row.attempts.map(asAttempt).filter((item): item is ExplainAttempt => item !== null)
    : [];
  const stages = Array.isArray(row.stages)
    ? row.stages.map(asStage).filter((item): item is ExplainStage => item !== null)
    : [];
  const nextRaw = row.next;
  let next: ExplainNext | null = null;
  if (nextRaw && typeof nextRaw === "object") {
    const kind = asText((nextRaw as { kind?: unknown }).kind, 40) || "askback";
    const options = Array.isArray((nextRaw as { options?: unknown }).options)
      ? ((nextRaw as { options: unknown[] }).options
          .map(asOption)
          .filter((item): item is ExplainNextOption => item !== null))
      : [];
    next = { kind, options };
  }
  const row_count = row.row_count === null ? null : asInt(row.row_count);
  return {
    version: 1,
    understood,
    ontology,
    tables,
    attempts,
    row_count: row_count === undefined ? null : row_count,
    stopped_because: asStopped(row.stopped_because),
    missing: asStringList(row.missing),
    next,
    stages,
    redacted: asStringList(row.redacted),
  };
}

function clarifySeed(value: unknown): { clarify_id: string; question: string } | null {
  if (!value || typeof value !== "object") return null;
  const row = value as { clarify_id?: unknown; question?: unknown };
  const clarify_id = asText(row.clarify_id, 80);
  if (!clarify_id) return null;
  return { clarify_id, question: asText(row.question, 400) };
}

/**
 * Ask-back card body from explain.next.options, using the existing clarify ids
 * so a tap still posts /v1/chat/clarify/pick. Null when the flag is off.
 */
export function readExplainAskback(env: ExplainFields): {
  clarify_id: string;
  question: string;
  readings: { reading_id: string; label: string }[];
} | null {
  const explain = parseExplain(env.explain);
  if (!explain || !explain.next || explain.next.kind !== "askback") return null;
  const options = explain.next.options;
  if (options.length < 1 || options.length > 4) return null;
  const seed = clarifySeed(env.clarify);
  if (!seed) return null;
  const seen = new Set<string>();
  const readings: { reading_id: string; label: string }[] = [];
  for (const option of options) {
    if (seen.has(option.id)) return null;
    seen.add(option.id);
    readings.push({ reading_id: option.id, label: option.label });
  }
  return {
    clarify_id: seed.clarify_id,
    question: seed.question || "What should I try next?",
    readings,
  };
}
