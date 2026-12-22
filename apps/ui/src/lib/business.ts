import { describeApiError } from "./api";

/** BUSINESS-VIEW-01. The template and its figures come from the API; nothing is invented here. */

export type Row = Record<string, unknown>;
export type TileStatus = "ok" | "empty" | "unfitted" | "missing" | "misfit" | "refit";
export type Tile = {
  id: string;
  group: string;
  kind: "series" | "rank" | "totals" | "table";
  title: string;
  question: string;
  needs: string;
  status: TileStatus;
  columns: string[];
  rows: Row[];
  row_count?: number;
  sql: string;
  /** What the first figure is, when its column name may not say. */
  unit?: "count" | "money";
  /** The step of a series that is not by month. */
  every?: "week";
  /** The day the rows were read, when the data says so. */
  as_of?: string;
};
export type Template = { id: string; title: string; chosen_by: "person" | "data"; options: { id: string; title: string }[] };
export type Point = {
  headline: string;
  because: string;
  do_next: string;
  tile: string;
  tone: "risk" | "chance" | "steady";
  /** The owner is already on this point. Decided by the API: a headline alone is not a point. */
  taken?: boolean;
};
export type Insights = { points: Point[]; dropped: number; failed: string; made_at?: number };
/** A point the owner took up, with the figure it rests on then and now. */
export type Action = {
  id: string;
  headline: string;
  do_next: string;
  tile: string;
  subject: string;
  column: string;
  before: number | null;
  now: number | null;
  gone: boolean;
  /** The figure cannot be read any more, for example after a rename. */
  lost?: boolean;
  started_at: number;
};
export type BusinessView = {
  space_id: string;
  tiles: Tile[];
  insights: Insights | null;
  actions?: Action[];
  tables: number;
  /** Absent from an API that knows only the trading page. */
  template?: Template;
};

async function call<T>(path: string, method: "GET" | "POST" | "DELETE", signal?: AbortSignal, body?: unknown): Promise<T> {
  const res = await fetch(`/api/v1/business/${path}`, {
    method, signal,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  if (!res.ok) throw new Error(describeApiError(await res.text()));
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const fetchBusiness = (space: string, signal?: AbortSignal) =>
  call<BusinessView>(encodeURIComponent(space), "GET", signal);
export const fitTile = (space: string, tile: string) =>
  call<{ id: string; status: string }>(`${encodeURIComponent(space)}/tiles/${tile}/fit`, "POST");
export const chooseTemplate = (space: string, template: string) =>
  call<Template>(`${encodeURIComponent(space)}/template`, "POST", undefined, { template });
export const makeInsights = (space: string) =>
  call<Insights>(`${encodeURIComponent(space)}/insights`, "POST");

export const followPoint = (space: string, headline: string) =>
  call<Action>(`${encodeURIComponent(space)}/actions`, "POST", undefined, { headline });
export const stopFollowing = (space: string, id: string) =>
  call<void>(`${encodeURIComponent(space)}/actions/${id}`, "DELETE");

export const needsFit = (t: Tile): boolean => t.status === "unfitted" || t.status === "refit";

const isNumber = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
/** DuckDB decimals arrive as strings. A date or a code is not a figure. */
export function figure(v: unknown): number | null {
  if (isNumber(v)) return v;
  if (typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v) && !/^0\d/.test(v)) return Number(v);
  return null;
}

export function valueColumns(t: Tile): string[] {
  return t.columns.filter((c) => t.rows.some((r) => figure(r[c]) !== null));
}
export function labelColumn(t: Tile): string {
  const values = new Set(valueColumns(t));
  return t.columns.find((c) => !values.has(c)) ?? t.columns[0] ?? "";
}

const MONEY = /(_rm|myr|amount|sales|value|profit|revenue|outstanding|overdue|owed|total)/i;
const COUNT = /(count|number|num_|_num|orders|invoices|deals|qty|quantity|days|level|hand)/i;
export const isMoney = (column: string): boolean => MONEY.test(column) && !COUNT.test(column);

/** The tile says what its first figure is. A count never takes a money sign, whatever its column is called. */
export function moneyIn(t: Tile, column: string): boolean {
  if (t.unit === "count") return /(_rm\b|myr|amount|value|worth)/i.test(column) && !COUNT.test(column);
  if (t.unit === "money" && column === valueColumns(t)[0]) return !COUNT.test(column);
  return isMoney(column);
}

/** RM only when the customer's own column names say so. */
export function currencyOf(tiles: Tile[]): string {
  return tiles.some((t) => /_rm\b|myr/i.test(t.sql)) ? "RM " : "";
}

export function short(n: number): string {
  const a = Math.abs(n);
  if (a >= 1_000_000) return `${(n / 1_000_000).toFixed(a >= 10_000_000 ? 1 : 2)}m`;
  if (a >= 10_000) return `${Math.round(n / 1000)}k`;
  return n.toLocaleString("en-MY", { maximumFractionDigits: a < 100 && a % 1 ? 1 : 0 });
}
export const full = (n: number): string => n.toLocaleString("en-MY", { maximumFractionDigits: 2 });

export function cell(column: string, v: unknown, currency: string, money = isMoney(column)): string {
  if (v === null || v === undefined || v === "") return "none";
  const n = figure(v);
  if (n !== null) return money ? currency + Math.round(n).toLocaleString("en-MY") : full(n);
  const s = String(v);
  return /^\d{4}-\d{2}-\d{2}/.test(s) ? dayName(s) : s;
}
export function dayName(iso: string): string {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}
export function monthName(ym: string, long = false): string {
  const d = new Date(`${ym.slice(0, 7)}-01T00:00:00`);
  if (Number.isNaN(d.getTime())) return ym;
  return d.toLocaleDateString("en-GB", { month: long ? "long" : "short", ...(long && { year: "numeric" }) });
}
/** The key of one bar: a month, or the Monday a week starts on. */
export const periodKey = (t: Tile, v: unknown): string => String(v).slice(0, t.every === "week" ? 10 : 7);
export function periodName(key: string, long = false): string {
  if (key.length < 10) return monthName(key, long);
  return long ? `the week of ${dayName(key)}` : dayName(key).replace(/ \d{4}$/, "");
}
/** The period that was still running when the data was read, or today when it does not say. */
export function runningPeriod(t: Tile, today = new Date()): string {
  const read = t.as_of ? new Date(`${t.as_of}T00:00:00`) : today;
  const last = read < today ? read : today;
  const d = new Date(last.getFullYear(), last.getMonth(), last.getDate());
  if (t.every === "week") d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return periodKey(t, iso);
}
export const heading = (column: string): string => {
  const s = column.replace(/_(rm|myr)$/i, "").replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

export type Kpi = { id: string; label: string; value: string; note: string; tile: string; bad?: boolean };

/** Headline figures, each read off a tile. The month still running is never compared. */
export function kpis(tiles: Tile[], today = new Date()): Kpi[] {
  const by = new Map(tiles.filter((t) => t.status === "ok").map((t) => [t.id, t]));
  const cur = currencyOf(tiles);
  const out: Kpi[] = [];
  for (const [id, label] of [
    ["sales_by_month", "Sales"], ["profit_by_month", "Gross profit"],
    ["work_by_week", "Finished"], ["money_in_by_month", "Money in"], ["spending_by_month", "Spending"],
  ]) {
    const t = by.get(id);
    if (!t) continue;
    const [name, value] = [labelColumn(t), valueColumns(t)[0]];
    const rows = t.rows.filter((r) => periodKey(t, r[name]) < runningPeriod(t, today));
    const called = (r: Row) => periodName(periodKey(t, r[name]), true);
    const last = rows[rows.length - 1];
    const before = rows[rows.length - 2];
    const n = last ? figure(last[value]) : null;
    if (!last || n === null) continue;
    const p = before ? figure(before[value]) : null;
    const change = p ? Math.round(((n - p) / Math.abs(p)) * 100) : null;
    const note =
      change === null
        ? ""
        : change === 0
          ? `level with ${called(before)}`
          : `${change > 0 ? "up" : "down"} ${Math.abs(change)}% on ${called(before)}`;
    out.push({
      id,
      label: `${label}, ${called(last)}`,
      value: (t.unit === "count" ? "" : cur) + short(n),
      note,
      tile: id,
      bad: change !== null && (id === "spending_by_month" ? change > 0 : change < 0),
    });
  }
  const open = by.get("open_work");
  if (open) {
    const nums = valueColumns(open).map((c) => figure(open.rows[0][c]) ?? 0);
    const note = nums.length > 2 ? `${full(Math.round(nums[1]))} days old on average, the oldest is ${full(Math.round(nums[2]))} days` : "";
    out.push({ id: "open_work", label: "Open work", value: short(nums[0]), note, tile: "stuck_reviews" });
  }
  const owed = by.get("owed");
  if (owed) {
    const nums = valueColumns(owed).map((c) => figure(owed.rows[0][c]) ?? 0);
    const [all, late] = [nums[0], nums[1]];
    out.push({
      id: "owed",
      label: "Customers owe you",
      value: cur + short(all),
      note: late === undefined ? "" : `${cur}${short(late)} is past due`,
      tile: "overdue_customers",
      bad: !!late,
    });
  }
  const pipe = by.get("pipeline");
  if (pipe) {
    const [value, count] = valueColumns(pipe);
    const sum = (c?: string) => (c ? pipe.rows.reduce((s, r) => s + (figure(r[c]) ?? 0), 0) : null);
    const deals = sum(count);
    out.push({
      id: "pipeline",
      label: "Open deals",
      value: cur + short(sum(value) ?? 0),
      note: deals === null ? "" : `${full(deals)} deals`,
      tile: "pipeline",
    });
  }
  return out;
}

/** Runs `job` over `items`, `width` at a time. */
export async function pool<T>(items: T[], width: number, job: (item: T) => Promise<void>): Promise<void> {
  const queue = [...items];
  const next = async (): Promise<void> => {
    for (let item = queue.shift(); item !== undefined; item = queue.shift()) await job(item);
  };
  await Promise.all(Array.from({ length: Math.min(width, items.length) }, next));
}

/** What happened to an action's figure, in words. It never says the action caused it. */
export function outcome(a: Action, tile: Tile | undefined, currency: string): string {
  if (a.before === null) return "No single figure to follow for this one.";
  const show = (n: number) => cell(a.column, n, currency, tile ? moneyIn(tile, a.column) : undefined);
  if (a.gone) return `Was ${show(a.before)}. ${a.subject || "It"} is no longer in "${tile?.title ?? "the list"}".`;
  if (a.lost || a.now === null) return `Was ${show(a.before)}. ${a.subject || "This figure"} cannot be found in your data now, so there is nothing to compare. A changed name does this.`;
  if (a.now === a.before) return `${show(a.before)} when you started. No change yet.`;
  return `${show(a.before)} when you started, ${show(a.now)} now.`;
}
