import type { ContributingSource } from "@/lib/types";

export type SourceGroups = {
  used: ContributingSource[];
  looked: ContributingSource[] | null;
};

function asSources(raw: unknown): ContributingSource[] | null {
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const out: ContributingSource[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") return null;
    const rec = item as Record<string, unknown>;
    if (typeof rec.ref_id !== "string" || typeof rec.container !== "string") return null;
    out.push(item as ContributingSource);
  }
  return out;
}

/**
 * Split "used" from "only looked at" when the envelope already distinguishes
 * them. No local heuristic: a missing field means list contributing_sources as given.
 */
export function sourceGroups(envelope: object): SourceGroups {
  const rec = envelope as Record<string, unknown>;
  const used = asSources(rec.contributing_sources) ?? [];
  const looked =
    asSources(rec.looked_at_sources) ??
    asSources(rec.sources_looked_at) ??
    asSources(rec.retrieved_only_sources);
  return { used, looked };
}
