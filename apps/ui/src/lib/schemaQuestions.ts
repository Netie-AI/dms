/**
 * Three first questions from the loaded schema. Names come from the Space.
 * Prefer API / ontology measures. No hardcoded domain pack (SKU, warehouse).
 */

import type { SpaceOntologyBody } from "@/lib/types";

type TreeNode = {
  id: string;
  label: string;
  kind: string;
  children?: TreeNode[] | null;
};

type LibraryTree = {
  nodes?: TreeNode[] | null;
};

export type SchemaObject = {
  name: string;
  attributes?: { name: string; type: string }[];
  /** Measure names the ontology API already returned for this view. */
  measures?: string[];
};

const NUMERIC = /^(int|integer|bigint|smallint|tinyint|decimal|numeric|float|double|real|number|money)/i;
const MAGNITUDE = /^(decimal|numeric|float|double|real|number|money)/i;
const TEMPORAL = /^(date|time|timestamp|datetime|year)/i;
const ID_NAME = /^(id|uuid|guid|pk)$|_id$/i;
/** Structural tokens the founder named, not a domain vocabulary. */
const YEAR_NAME = /(^|_)(year|yr)(_|$)/i;
const CODE_NAME = /(^|_)code(_|$)/i;
const RATE_NAME = /(^|_)(rate|pct|percent)(_|$)/i;

export function plainName(name: string): string {
  const stem = (name.split(".").pop() ?? name).replace(/[_-]+/g, " ").trim();
  return stem.replace(/\s+/g, " ");
}

function add(out: string[], seen: Set<string>, limit: number, question: string): void {
  const text = question.trim();
  if (!text || seen.has(text) || out.length >= limit) return;
  seen.add(text);
  out.push(text);
}

function looksLikeMeasure(col: { name: string; type: string }): boolean {
  const type = col.type.trim();
  const name = col.name.trim();
  if (!NUMERIC.test(type) || TEMPORAL.test(type)) return false;
  if (ID_NAME.test(name) || YEAR_NAME.test(name) || CODE_NAME.test(name) || RATE_NAME.test(name)) {
    return false;
  }
  return MAGNITUDE.test(type) || NUMERIC.test(type);
}

/** Up to three tap-to-ask questions from measures, then tables and columns. */
export function questionsFromSchema(objects: SchemaObject[], limit = 3): string[] {
  const tables = objects.filter((row) => (row.name || "").trim() || (row.measures?.length ?? 0));
  if (!tables.length) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const row of tables) {
    for (const measure of row.measures ?? []) {
      add(out, seen, limit, `What is ${plainName(measure)}?`);
    }
  }
  const ranked = [...tables]
    .filter((row) => (row.name || "").trim())
    .sort(
      (a, b) =>
        (b.attributes?.length ?? 0) - (a.attributes?.length ?? 0) || a.name.localeCompare(b.name),
    );
  if (!ranked.length) return out.slice(0, limit);
  const first = ranked[0];
  const label = plainName(first.name);
  add(out, seen, limit, `How many rows are in ${label}?`);
  const numeric = first.attributes?.find((col) => looksLikeMeasure(col));
  if (numeric) {
    add(out, seen, limit, `What is the total of ${plainName(numeric.name)} in ${label}?`);
  }
  const dim = first.attributes?.find(
    (col) =>
      col.name !== numeric?.name &&
      !NUMERIC.test(col.type) &&
      !TEMPORAL.test(col.type) &&
      !ID_NAME.test(col.name) &&
      !YEAR_NAME.test(col.name) &&
      !CODE_NAME.test(col.name),
  );
  if (dim) add(out, seen, limit, `Show ${label} by ${plainName(dim.name)}`);
  for (const extra of ranked.slice(1)) {
    add(out, seen, limit, `How many rows are in ${plainName(extra.name)}?`);
  }
  add(out, seen, limit, `What is in ${label}?`);
  return out.slice(0, limit);
}

function measureName(row: unknown): string {
  if (typeof row === "string") return row.trim();
  if (row && typeof row === "object" && "name" in row) {
    const name = (row as { name?: unknown }).name;
    return typeof name === "string" ? name.trim() : "";
  }
  return "";
}

export function objectsFromOntology(body: SpaceOntologyBody | null | undefined): SchemaObject[] {
  const views = body?.ontologies ?? [];
  const answering = views.filter((view) => view.answers_asks);
  const use = answering.length ? answering : views;
  const objects: SchemaObject[] = [];
  const measures: string[] = [];
  for (const view of use) {
    for (const row of view.measures ?? []) {
      const name = measureName(row);
      if (name) measures.push(name);
    }
    for (const row of view.objects ?? []) {
      const name = (row.name || row.source_table || "").trim();
      if (!name) continue;
      objects.push({ name, attributes: row.attributes });
    }
  }
  if (measures.length && objects.length) {
    objects[0] = { ...objects[0], measures };
  } else if (measures.length) {
    objects.push({ name: measures[0], measures });
  }
  return objects;
}

function walkLeaves(nodes: TreeNode[] | null | undefined, out: SchemaObject[]): void {
  for (const node of nodes ?? []) {
    if (node.kind === "leaf") {
      const name = (node.label || node.id || "").trim();
      if (name) out.push({ name });
    }
    if (node.children?.length) walkLeaves(node.children, out);
  }
}

export function objectsFromTree(tree: LibraryTree | null | undefined): SchemaObject[] {
  const out: SchemaObject[] = [];
  walkLeaves(tree?.nodes, out);
  return out;
}
