/** Parse `/studio?space=` and optional `&persona=` without routing to an error page. */

export const UNKNOWN_SPACE_NOTICE =
  "That Space is not in this list. Pick one from the Space menu.";

export type StudioDeepLink = {
  spaceId: string | null;
  personaId: string | null;
};

export type DeepLinkResolution =
  | { kind: "selected"; spaceId: string; notice: null }
  | { kind: "unknown"; spaceId: null; notice: string }
  | { kind: "none"; spaceId: null; notice: null };

export function parseStudioDeepLink(search: string): StudioDeepLink {
  const raw = search.startsWith("?") ? search.slice(1) : search;
  const q = new URLSearchParams(raw);
  const spaceId = q.get("space")?.trim() || null;
  const personaId = q.get("persona")?.trim() || null;
  return { spaceId, personaId };
}

export function resolveStudioDeepLink(
  requestedSpaceId: string | null,
  grantedIds: readonly string[],
): DeepLinkResolution {
  if (!requestedSpaceId) {
    return { kind: "none", spaceId: null, notice: null };
  }
  if (grantedIds.includes(requestedSpaceId)) {
    return { kind: "selected", spaceId: requestedSpaceId, notice: null };
  }
  return { kind: "unknown", spaceId: null, notice: UNKNOWN_SPACE_NOTICE };
}

export function studioSpaceHref(
  pathname: string,
  spaceId: string,
  personaId?: string | null,
): string {
  const q = new URLSearchParams();
  q.set("space", spaceId);
  const persona = personaId?.trim() ?? "";
  if (persona) q.set("persona", persona);
  const path = pathname.replace(/\/+$/, "") || "/studio";
  return `${path}?${q.toString()}`;
}
