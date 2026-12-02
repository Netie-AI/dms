import { displaySource, type DisplaySource } from "./displaySafe";

export type SourceGroups = {
  used: DisplaySource[];
  looked: DisplaySource[] | null;
};

function asSources(
  raw: unknown,
  grantedMembers: ReadonlySet<string>,
): DisplaySource[] | null {
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const out: DisplaySource[] = [];
  for (const item of raw) {
    const src = displaySource(item, grantedMembers);
    if (!src) return null;
    out.push(src);
  }
  return out;
}

/**
 * Split "used" from "only looked at" when the envelope already distinguishes
 * them. No local heuristic: a missing field means list contributing_sources as given.
 * Each source is display-safe: no origin_uri, no snippet, member only if granted.
 */
export function sourceGroups(
  envelope: object,
  grantedMembers: ReadonlySet<string> = new Set(),
): SourceGroups {
  const rec = envelope as Record<string, unknown>;
  const used = asSources(rec.contributing_sources, grantedMembers) ?? [];
  const looked =
    asSources(rec.looked_at_sources, grantedMembers) ??
    asSources(rec.sources_looked_at, grantedMembers) ??
    asSources(rec.retrieved_only_sources, grantedMembers);
  return { used, looked };
}
