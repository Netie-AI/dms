/**
 * "Make it a job" (crew issue #13): an answer opens Netie Crew with its question and the address
 * of the answer, so a person can turn it into a job there. It only opens a page: nothing is sent,
 * nothing is stored, and DMS learns nothing back.
 *
 * The address of Crew comes from the list of apps (lib/netieBar.ts). Here is the other way, for a
 * site without a list: one build setting, DMS_CREW_URL. Unset, blank or unsafe, there is no
 * button. The link is <crew>/app#/jobs?new=<text>&from=dms&ref=<address>, and everything behind
 * the # is at most 4,000 characters, so the question never reaches a server log on the way.
 */

export const CREW_HASH_MAX = 4000;

function buildSetting(): string {
  const value = import.meta.env.DMS_CREW_URL;
  return typeof value === "string" ? value : "";
}

/** The Crew origin and path with no trailing slash, or null when there is no safe setting. */
export function crewBase(raw: string = buildSetting()): string | null {
  const text = raw.trim();
  if (!text) return null;
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  if (url.username || url.password || url.search || url.hash) return null;
  return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
}

function hashFor(text: string, ref: string): string {
  return `/jobs?new=${encodeURIComponent(text)}&from=dms&ref=${encodeURIComponent(ref)}`;
}

/**
 * The Crew link for one answer, or null when there is no base, no question or no address.
 * A long question is cut, never the address: the address is how Crew finds the answer again.
 */
export function crewJobHref(base: string | null, question: string, ref: string): string | null {
  const text = question.replace(/\s+/g, " ").trim();
  if (!base || !text || !ref) return null;
  if (hashFor("", ref).length > CREW_HASH_MAX) return null;
  let chars = Array.from(text);
  let hash = hashFor(text, ref);
  while (hash.length > CREW_HASH_MAX && chars.length > 0) {
    // Cut by whole characters (never half a surrogate pair), most at once while far over.
    const over = hash.length - CREW_HASH_MAX;
    chars = chars.slice(0, Math.max(0, chars.length - Math.max(1, Math.floor(over / 9))));
    hash = hashFor(`${chars.join("").trimEnd()}…`, ref);
  }
  if (chars.length === 0) return null;
  return `${base}/app#${hash}`;
}

/** The address of an answer: its record in this DMS's Audit page. Null without an audit id. */
export function answerAddress(origin: string, auditId: string | null | undefined): string | null {
  if (!auditId) return null;
  return `${origin}/audit?answer=${encodeURIComponent(auditId)}`;
}
