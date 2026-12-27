/**
 * Three first questions from the loaded schema. Names come from the Space.
 * No hardcoded domain pack (SKU, warehouse, supplier).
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
};

const NUMERIC = /^(int|integer|bigint|smallint|tinyint|decimal|numeric|float|double|real|number|money)/i;
const TEMPORAL = /^(date|time|timestamp|datetime)/i;
const ID_NAME = /^(id|uuid|guid|pk)$|_id$/i;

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

/** Up to three tap-to-ask questions from tables and columns that are actually loaded. */
export function questionsFromSchema(objects: SchemaObject[], limit = 3): string[] {
  const tables = objects.filter((row) => (row.name || "").trim());
  if (!tables.length) return [];
  const ranked = [...tables].sort(
    (a, b) => (b.attributes?.length ?? 0) - (a.attributes?.length ?? 0) || a.name.localeCompare(b.name),
  );
  const out: string[] = [];
  const seen = new Set<string>();
  const first = ranked[0];
  const label = plainName(first.name);
  add(out, seen, limit, `How many rows are in ${label}?`);
  const numeric = first.attributes?.find((col) => NUMERIC.test(col.type) && !ID_NAME.test(col.name));
  if (numeric) {
    add(out, seen, limit, `What is the total of ${plainName(numeric.name)} in ${label}?`);
  }
  const dim = first.attributes?.find(
    (col) =>
      col.name !== numeric?.name &&
      !NUMERIC.test(col.type) &&
      !TEMPORAL.test(col.type) &&
      !ID_NAME.test(col.name),
  );
  if (dim) add(out, seen, limit, `Show ${label} by ${plainName(dim.name)}`);
  for (const extra of ranked.slice(1)) {
    add(out, seen, limit, `How many rows are in ${plainName(extra.name)}?`);
  }
  add(out, seen, limit, `What is in ${label}?`);
  return out.slice(0, limit);
}

export function objectsFromOntology(body: SpaceOntologyBody | null | undefined): SchemaObject[] {
  const views = body?.ontologies ?? [];
  const answering = views.filter((view) => view.answers_asks);
  const use = answering.length ? answering : views;
  const objects: SchemaObject[] = [];
  for (const view of use) {
    for (const row of view.objects ?? []) {
      const name = (row.name || row.source_table || "").trim();
      if (!name) continue;
      objects.push({ name, attributes: row.attributes });
    }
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
