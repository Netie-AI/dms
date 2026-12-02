import type { SpaceSummary } from "./types";

/**
 * Session-stable Space list.
 * A later fetch may refresh rows already on screen. It must not insert or reorder
 * unless the user asked to replace the list (first adopt, or an explicit refresh).
 * Spaces the user just created stay even when the server list has not caught up.
 */
export function applyFetchedSpaces(
  prev: SpaceSummary[],
  incoming: SpaceSummary[],
  opts: { replace: boolean; keepIds?: ReadonlySet<string> },
): SpaceSummary[] {
  const keepIds = opts.keepIds ?? new Set<string>();
  if (opts.replace) {
    const incomingIds = new Set(incoming.map((s) => s.id));
    const extras = prev.filter((s) => keepIds.has(s.id) && !incomingIds.has(s.id));
    return extras.length ? [...incoming, ...extras] : incoming;
  }
  const byId = new Map(incoming.map((s) => [s.id, s]));
  return prev.map((s) => byId.get(s.id) ?? s);
}

/** Put a just-created Space at the end. An id already in the list is updated in place. */
export function insertCreatedSpace(prev: SpaceSummary[], space: SpaceSummary): SpaceSummary[] {
  if (prev.some((s) => s.id === space.id)) {
    return prev.map((s) => (s.id === space.id ? space : s));
  }
  return [...prev, space];
}
