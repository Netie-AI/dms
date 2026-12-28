/**
 * A question in an address. DMS does not keep an answer, so the way back to one is its question: the
 * address opens the chat in the same Space with the question in the box, and the person presses to ask
 * it again. Everything stands behind the #, so no server log on the way holds it.
 */

/** Netie Crew takes no longer address as a way back (docs/SUITE.md there). */
export const ASK_ADDRESS_MAX = 2000;

/** What a person cannot see is taken out, so that what stands in the box is all there is. */
const UNSEEN = /[^\P{C}\n]/gu;

/** The address that opens this question again. A question too long for one gives the address of DMS. */
export function askAddress(origin: string, question: string, spaceId?: string | null): string | null {
  const text = question.trim();
  if (!text) return null;
  const space = spaceId ? `&space=${encodeURIComponent(spaceId)}` : "";
  const address = `${origin}/#ask=${encodeURIComponent(text)}${space}`;
  return address.length <= ASK_ADDRESS_MAX ? address : `${origin}/`;
}

/** The question and the Space in a hash, or null when it holds no question. */
export function readAsk(hash: string): { question: string; spaceId: string | null } | null {
  const given = new URLSearchParams(hash.replace(/^#/, ""));
  const question = (given.get("ask") ?? "").replace(UNSEEN, "").trim();
  return question ? { question, spaceId: given.get("space") } : null;
}
