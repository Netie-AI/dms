/** SPACE-CLEAN-01: what the clean routes send, and the words for it (DMS_SPACE_CLEAN). */

import type { PromoteReceiptState } from "@/lib/api";

export type CleanProblem = { code: string; said: string; fix: string; column?: string };

export type CleanAction = "fix" | "set_aside" | "name" | "ask";

export type Finding = {
  id: string;
  kind: string;
  column: string | null;
  rows: number;
  before: string | null;
  after: string | null;
  action: CleanAction;
  choices: Record<string, string>;
  detail: Record<string, unknown>;
  new_since_apply?: boolean;
};

export type TableScan = {
  table: string;
  relation: string;
  rows: number;
  columns: number;
  findings: Finding[];
  not_checked: { kind: string; why: string }[];
  scanned_at: string;
};

export type TableProgress = {
  table: string;
  state: "waiting" | "reading" | "done" | "failed";
  step: string | null;
  rows_read: number;
  rows_total: number | null;
  result?: TableScan;
  problem?: CleanProblem;
};

export type ScanJob = {
  job_id: string;
  space_id: string;
  state: "running" | "done";
  tables: TableProgress[];
};

export type Figure = { table: string; table_read: string; rows: number };

export type AppliedState = {
  state: "applied" | "undone";
  run_id: string | null;
  fixes: { id: string; kind: string; column: string | null; choice: string | null }[];
  new_findings: Finding[];
  applied_at: string | null;
  undone_at: string | null;
  actor: string | null;
};

export type TableView = {
  table: string;
  scan: TableScan | null;
  applied: AppliedState | null;
  figure: Figure;
  receipt: PromoteReceiptState;
};

export type SetAside = { reason: string; column: string | null; rows: number };

export type ApplyResult = {
  run_id: string;
  table: string;
  kept_table: string;
  aside_table: string;
  rows_in: number;
  rows_kept: number;
  rows_set_aside: number;
  set_aside: SetAside[];
  changed: { id: string; kind: string; column: string; rows_changed: number }[];
  figure_before: Figure;
  figure_after: Figure;
  receipt: PromoteReceiptState;
};

export type UndoResult = { table: string; state: "undone"; figure_before: Figure; figure_after: Figure };

/** A refusal: DMS said what happened and what to do, or one sentence of our own. */
export class CleanRefused extends Error {
  constructor(readonly problem: CleanProblem) {
    super(`${problem.said} ${problem.fix}`);
  }
}

export function refusalProblem(status: number, detail: unknown): CleanProblem {
  if (detail && typeof detail === "object" && "said" in detail && "fix" in detail) {
    return detail as CleanProblem;
  }
  if (detail === "steward_grant_required") {
    return {
      code: "steward",
      said: "Only a steward may clean a Space's data.",
      fix: "Ask your administrator to make you a steward of this Space.",
    };
  }
  if (detail === "space_not_found") {
    return { code: "space", said: "This Space was not found.", fix: "Pick one of your Spaces." };
  }
  if (status === 401) return { code: "auth", said: "You are signed out.", fix: "Sign in, then try again." };
  if (status === 403) {
    return {
      code: "gate",
      said: "This was not allowed, so nothing was changed.",
      fix: "Check with your administrator that Cortex is running.",
    };
  }
  return { code: "down", said: "DMS did not answer, so nothing was changed.", fix: "Try again in a minute." };
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      ...init,
      headers: init?.body ? { "Content-Type": "application/json" } : undefined,
    });
  } catch {
    throw new CleanRefused(refusalProblem(0, null));
  }
  const body = (await res.json().catch(() => null)) as (T & { detail?: unknown }) | null;
  if (!res.ok || body === null) throw new CleanRefused(refusalProblem(res.status, body?.detail));
  return body;
}

const at = (spaceId: string) => `/v1/spaces/${encodeURIComponent(spaceId)}/clean`;

export function fetchCleanTables(spaceId: string): Promise<{ space_id: string; tables: string[] }> {
  return call(at(spaceId));
}

export function startLook(spaceId: string, tables: string[] = []): Promise<ScanJob> {
  return call(`${at(spaceId)}/scans`, { method: "POST", body: JSON.stringify({ tables }) });
}

export function readLook(spaceId: string, jobId: string): Promise<ScanJob> {
  return call(`${at(spaceId)}/scans/${encodeURIComponent(jobId)}`);
}

export function fetchTableView(spaceId: string, table: string): Promise<TableView> {
  return call(`${at(spaceId)}/table?${new URLSearchParams({ table })}`);
}

export function applyFixes(
  spaceId: string,
  table: string,
  fixes: string[],
  choices: Record<string, string>,
): Promise<ApplyResult> {
  return call(`${at(spaceId)}/apply`, {
    method: "POST",
    body: JSON.stringify({ table, fixes, choices }),
  });
}

export function undoFixes(spaceId: string, table: string): Promise<UndoResult> {
  return call(`${at(spaceId)}/undo`, { method: "POST", body: JSON.stringify({ table }) });
}

// --- words ------------------------------------------------------------------------

export function count(n: number): string {
  return n.toLocaleString("en-US");
}

export function rowsWord(n: number): string {
  return n === 1 ? "1 row" : `${count(n)} rows`;
}

/** The heading of one finding: plain words, the column named. */
export function findingTitle(f: Finding): string {
  const col = f.column ?? "";
  switch (f.kind) {
    case "duplicate_rows":
      return "Repeated rows";
    case "blank_key":
      return `Rows with no ${col}`;
    case "extra_spaces":
      return `Spaces before or after values in ${col}`;
    case "letter_case":
      return `One value written in different letter case in ${col}`;
    case "number_as_text":
      return `Numbers kept as text in ${col}`;
    case "date_as_text":
      return `Dates kept as text in ${col}`;
    case "mixed_date_order":
      return `Dates in ${col} can be read two ways`;
    case "negative_values":
      return `Negative numbers in ${col}`;
    case "cancelled_lines":
      return `Cancelled lines in ${col}`;
    case "impossible_dates":
      return `Dates in ${col} that cannot be right`;
    case "impossible_numbers":
      return `Values in ${col} that are not a number`;
    default:
      return col ? `${f.kind} in ${col}` : f.kind;
  }
}

/** What Apply will do with it, in one sentence. */
export function findingPlan(f: Finding): string {
  const rows = rowsWord(f.rows);
  const notRead = Number(f.detail?.not_read ?? 0);
  const rest = notRead ? ` ${rowsWord(notRead)} cannot be read and will be set aside, not emptied.` : "";
  switch (f.kind) {
    case "duplicate_rows":
      return `${rows} copy another row exactly. One copy is kept; the ${f.rows === 1 ? "copy is" : "copies are"} set aside.`;
    case "blank_key":
      return `${rows} have no ${f.column}, which is different on every other row. They are set aside.`;
    case "extra_spaces":
      return `${rows} will have the spaces taken off.`;
    case "letter_case":
      return `${rows} will be written the way most rows write them.`;
    case "number_as_text":
      return `${rows} will be read as numbers.${rest}`;
    case "date_as_text":
      return `${rows} will be read as dates.${rest}`;
    case "mixed_date_order":
      return `${rows} look like 03/04/2024. Choose how to read them. Dates that cannot be read that way are set aside.`;
    case "negative_values":
      return `${rows} below zero. They may be refunds or returns, so DMS keeps them.`;
    case "cancelled_lines":
      return `${rows} say cancelled. DMS keeps them; decide in your question whether to count them.`;
    case "impossible_dates":
      return `${rows} before 1900 or more than 100 years ahead. They are set aside.`;
    case "impossible_numbers":
      return `${rows} hold infinity or not-a-number. They are set aside.`;
    default:
      return rows;
  }
}

/** A value as it is, with its spaces visible. */
export function shownValue(value: string): string {
  return `“${value.replace(/^ +| +$/g, (m) => "·".repeat(m.length))}”`;
}

export function orderWords(order: string): string {
  return order === "day_first" ? "Day first" : order === "month_first" ? "Month first" : order;
}

export function reasonWords(s: SetAside): string {
  const col = s.column ?? "";
  if (s.reason === "duplicate_row") return "a copy of another row";
  if (s.reason === "blank_key") return `no ${col}`;
  if (s.reason === "not_a_number") return `${col} is not a number`;
  if (s.reason === "not_a_date") return `${col} is not a date`;
  if (s.reason === "too_many_decimals") return `${col} has more decimals than can be kept exactly`;
  if (s.reason === "impossible_date") return `${col} is a date that cannot be right`;
  if (s.reason === "impossible_number") return `${col} is not a finite number`;
  if (s.reason.startsWith("date_not_")) {
    return `${col} cannot be read ${orderWords(s.reason.slice("date_not_".length)).toLowerCase()}`;
  }
  return col ? `${s.reason} (${col})` : s.reason;
}

export function stepWords(t: TableProgress): string {
  if (t.state === "waiting") return "Waiting";
  if (t.state === "failed") return t.problem?.said ?? "DMS could not finish reading this table.";
  if (t.state === "done") return "Checked";
  if (t.step === "repeats") return "Looking for repeated rows";
  if (t.step === "values") return "Checking values";
  if (t.step === "reading") return "Reading rows";
  return "Counting rows";
}

export function progressLine(t: TableProgress): string {
  if (t.rows_total == null) return t.state === "waiting" ? "Not started" : "Counting rows";
  return `${count(t.rows_read)} of ${rowsWord(t.rows_total)} read`;
}

export function figureLine(f: Figure): string {
  return `${rowsWord(f.rows)}, read from ${f.table_read}.`;
}

export function conservationLine(r: Pick<ApplyResult, "rows_in" | "rows_kept" | "rows_set_aside">): string {
  return `Rows in ${count(r.rows_in)} = kept ${count(r.rows_kept)} + set aside ${count(r.rows_set_aside)}`;
}

/** Fixes ticked by default: everything Apply can do. Named lines are not ticked; dates
 * read two ways wait for a choice. */
export function defaultPicks(findings: Finding[]): Set<string> {
  return new Set(findings.filter((f) => f.action === "fix" || f.action === "set_aside").map((f) => f.id));
}

/** Why Apply cannot be pressed yet, or null. */
export function applyBlocked(
  findings: Finding[],
  picked: ReadonlySet<string>,
  choices: Record<string, string>,
): string | null {
  const asks = findings.filter((f) => f.action === "ask" && picked.has(f.id));
  const open = asks.find((f) => !choices[f.id]);
  if (open) return `Choose day first or month first for ${open.column} first.`;
  if (picked.size === 0) return "Tick at least one fix.";
  return null;
}
