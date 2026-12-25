/**
 * 124c TAG-PREVIEW (ONTO-CONFIRM-UX-01): a steward marks one column as "not personal".
 *
 * The tag lets a refusal list the column's stored values to anyone who asks, and those
 * values go into the prompt of the model that writes the answer. So the steward sees
 * every value the tag releases before confirming. The server checks the column first:
 * a column holding an email, phone or NRIC is refused with the kind only, never a value.
 * The confirm carries the digest of what was shown; a sample that changed since is
 * refused, so a tag records only what the steward saw.
 */

export const CONSEQUENCE =
  "These values will be shown to anyone who asks in this Space, and sent to the model that writes the answer.";

export type TagPreview =
  | { kind: "preview"; column: string; values: string[]; digest: string }
  | { kind: "refused"; message: string };

export type TagResult = { kind: "tagged" } | { kind: "refused"; message: string };

type Where = { spaceId: string; table: string; column: string };

const FALLBACK = "That column could not be marked. Try again in a minute.";

async function refusal(res: Response): Promise<string> {
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
  const detail = body?.detail;
  if (detail && typeof detail === "object") {
    const message = (detail as { message?: unknown }).message;
    if (typeof message === "string" && message.trim()) return message;
  }
  if (res.status === 403) return "Only a data steward can mark a column as not personal.";
  return FALLBACK;
}

function query(where: Where): string {
  return new URLSearchParams({
    space_id: where.spaceId,
    table: where.table,
    column: where.column,
  }).toString();
}

export async function previewTag(where: Where, signal?: AbortSignal): Promise<TagPreview> {
  let res: Response;
  try {
    res = await fetch(`/api/v1/ontology/data/tags/non-personal/preview?${query(where)}`, { signal });
  } catch (err) {
    if (signal?.aborted) throw err;
    return { kind: "refused", message: FALLBACK };
  }
  if (!res.ok) return { kind: "refused", message: await refusal(res) };
  const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
  const values = Array.isArray(body?.values) ? body.values.filter((v) => typeof v === "string") : null;
  const digest = typeof body?.digest === "string" ? body.digest : "";
  if (!values || !/^[0-9a-f]{64}$/.test(digest)) return { kind: "refused", message: FALLBACK };
  return { kind: "preview", column: String(body?.column ?? ""), values: values as string[], digest };
}

export async function confirmTag(where: Where, digest: string): Promise<TagResult> {
  let res: Response;
  try {
    res = await fetch("/api/v1/ontology/data/tags/non-personal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        space_id: where.spaceId,
        table: where.table,
        column: where.column,
        digest,
      }),
    });
  } catch {
    return { kind: "refused", message: FALLBACK };
  }
  if (!res.ok) return { kind: "refused", message: await refusal(res) };
  return { kind: "tagged" };
}
