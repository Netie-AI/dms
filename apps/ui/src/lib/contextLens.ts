import { describeApiError } from "./api";

export type MapColumn = { name: string; type: string; key: boolean; values?: string[] };
export type MapTable = { name: string; label: string; rows: number; columns: MapColumn[]; definitions: boolean };
export type MapLink = { from: string; column: string; to: string; ref_column: string };
export type ContextMap = {
  tables: MapTable[];
  links: MapLink[];
  terms: { name: string; text: string; source: string }[];
  spellings: { table: string; column: string; values: string[] }[];
};
export type Bare = { text: string; sql: string | null; queries: number; failed: string; seconds: number };

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw new Error(describeApiError(await res.text()));
  return (await res.json()) as T;
}
export const fetchContextMap = async (space: string, signal?: AbortSignal) =>
  json<ContextMap>(await fetch(`/api/v1/context/map?space_id=${encodeURIComponent(space)}`, { signal }));
export const askBare = async (space: string, question: string) =>
  json<Bare>(
    await fetch("/api/v1/context/bare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ space_id: space, question }),
    }),
  );

const bare = (name: string) => (name.split(".").pop() ?? name).toLowerCase();
/** Strip the prefix every table of one upload shares ("kinabalu_invoices" reads "invoices"). */
export function plainLabels(tables: MapTable[]): Map<string, string> {
  const parts = tables.map((t) => t.label.split("_"));
  let n = 0;
  if (tables.length > 1) while (parts.every((p) => p.length > n + 1 && p[n] === parts[0][n])) n += 1;
  return new Map(tables.map((t, i) => [t.name, parts[i].slice(n).join(" ")]));
}

/** Tables a set of statements names. Whole words only, so "invoices" is not found in "invoice_lines". */
export function tablesIn(sql: string, tables: MapTable[]): Set<string> {
  const words = new Set((sql.toLowerCase().match(/[a-z0-9_]+/g) ?? []));
  return new Set(tables.filter((t) => words.has(bare(t.name))).map((t) => t.name));
}

/** Known writings of a value the statement filters on. */
export function spellingsIn(sql: string, map: ContextMap): ContextMap["spellings"] {
  return map.spellings.filter((s) => s.values.filter((v) => sql.includes(`'${v}'`)).length > 1);
}

export function starters(map: ContextMap): string[] {
  const labels = plainLabels(map.tables);
  const out: string[] = [];
  // The set that shows most: many writings, and a short form ("P. Pinang") over a case slip ("JOHOR").
  const weight = (v: string[]) => v.length + (v.some((x) => x.includes(".")) ? 1 : 0);
  const best = [...map.spellings].sort((a, b) => weight(b.values) - weight(a.values))[0];
  if (best) {
    const value = [...best.values].sort((a, b) => b.length - a.length).find((v) => !v.includes(".") && v !== v.toUpperCase()) ?? best.values[0];
    out.push(`How many ${labels.get(best.table) ?? "records"} are in ${value}?`);
  }
  for (const t of map.terms) {
    if (/^(sales|revenue|income)$/i.test(t.name)) out.push(`What were total ${t.name.toLowerCase()} last month?`);
    if (/profit|margin/i.test(t.name)) out.push(`What was our ${t.name.toLowerCase()} this year?`);
    if (/^(owed|outstanding|unpaid)/i.test(t.name)) out.push("How much do customers owe us?");
  }
  return out.slice(0, 4);
}

export type Spot = { x: number; y: number };
/** Tables on a ring ordered so linked ones sit together, the most linked in the middle. */
export function layout(tables: MapTable[], links: MapLink[], w: number, h: number): Map<string, Spot> {
  const key = new Map(tables.map((t) => [t.name.toLowerCase(), t.name]));
  const near = new Map<string, Set<string>>(tables.map((t) => [t.name, new Set()]));
  for (const l of links) {
    const [a, b] = [key.get(l.from.toLowerCase()), key.get(l.to.toLowerCase())];
    if (a && b && a !== b) { near.get(a)!.add(b); near.get(b)!.add(a); }
  }
  const degree = (n: string) => near.get(n)!.size;
  const order = [...tables].map((t) => t.name).sort((a, b) => degree(b) - degree(a) || a.localeCompare(b));
  const middle = order.length > 4 && degree(order[0]) > 1 ? [order[0]] : [];
  const left = order.filter((n) => !middle.includes(n));
  const ring: string[] = [];
  while (left.length) {
    const last = ring[ring.length - 1];
    const i = last ? left.findIndex((n) => near.get(last)!.has(n)) : 0;
    ring.push(left.splice(Math.max(i, 0), 1)[0]);
  }
  const spots = new Map<string, Spot>(middle.map((n) => [n, { x: w / 2, y: h / 2 }]));
  ring.forEach((n, i) => {
    const a = (i / ring.length) * Math.PI * 2 - Math.PI / 2;
    spots.set(n, { x: w / 2 + Math.cos(a) * (w / 2 - 88), y: h / 2 + Math.sin(a) * (h / 2 - 30) });
  });
  return spots;
}
