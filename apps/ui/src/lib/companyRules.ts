/**
 * Company rules from Word and PDF files (DMS_COMPANY_RULES, default off).
 *
 * An answer cites the rule the model applied: file, place, and the quoted line.
 * The envelope carries `rules` (and `rules_note` when none was cited) only while
 * the flag is on, so with it off nothing here renders.
 */

export type RuleCitationItem = {
  rule_id: string;
  file: string;
  file_version?: number;
  location: string;
  quote: string;
  doc_id: string;
  passage: number;
  page?: number | null;
  section?: string;
  href: string;
};

export type RuleFields = {
  rules?: unknown;
  rules_note?: unknown;
  rules_conflict?: unknown;
};

export type ProposedRule = RuleCitationItem & {
  status: string;
  version: number;
  approved_by?: string;
  current_file?: boolean;
};

export type RulePassage = {
  passage: number;
  page?: number | null;
  section?: string;
  location: string;
  text: string;
};

export type RuleDocumentView = {
  doc_id: string;
  file: string;
  version: number;
  kind: string;
  current: boolean;
  passages: RulePassage[];
};

export const OFFLINE = "Could not reach DMS. Check your connection and try again.";

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** Citations on an envelope. Anything that is not a whole citation is dropped. */
export function ruleCitations(env: RuleFields | null | undefined): RuleCitationItem[] {
  const raw = env?.rules;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const r = item as Record<string, unknown>;
    if (!text(r.file) || !text(r.quote) || !text(r.doc_id) || !text(r.href)) return [];
    if (!text(r.href).startsWith("/v1/studio/rules/documents/")) return [];
    return [
      {
        rule_id: text(r.rule_id),
        file: text(r.file),
        file_version: typeof r.file_version === "number" ? r.file_version : undefined,
        location: text(r.location),
        quote: text(r.quote),
        doc_id: text(r.doc_id),
        passage: typeof r.passage === "number" ? r.passage : 0,
        page: typeof r.page === "number" ? r.page : null,
        section: text(r.section),
        href: text(r.href),
      },
    ];
  });
}

/** The words beside the figure: Rule: file, place, “quoted line”. */
export function ruleLine(rule: Pick<RuleCitationItem, "file" | "location" | "quote">): string {
  const where = rule.location ? `${rule.file}, ${rule.location}` : rule.file;
  return `Rule: ${where}, “${rule.quote}”`;
}

/** The original file through the API; a PDF keeps its #page anchor. */
export function fileHref(rule: Pick<RuleCitationItem, "href">): string {
  return `/api${rule.href}`;
}

export const STEWARD_ONLY =
  "Only a steward can change company rules. Ask a steward of this Space to do it.";

/** The sentence a refusal carries, else one plain fallback. */
export async function refusalSentence(res: Response, fallback: string): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    const detail = body?.detail;
    if (detail && typeof detail === "object") {
      const message = (detail as Record<string, unknown>).message;
      if (typeof message === "string" && message) return message;
      // With sign-in on, the sign-in layer refuses a change by a member who is
      // no steward before the rules route runs, with a code and no sentence.
      if ((detail as Record<string, unknown>).code === "role_forbidden") return STEWARD_ONLY;
    }
  } catch {
    /* not JSON */
  }
  if (res.status === 404) return "Company rules are not turned on here. Ask your administrator.";
  return fallback;
}

type Result<T> = { ok: true; value: T } | { ok: false; error: string };

async function call<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<Result<T>> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, init);
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    return { ok: false, error: OFFLINE };
  }
  if (!res.ok) return { ok: false, error: await refusalSentence(res, fallback) };
  return { ok: true, value: (await res.json()) as T };
}

const q = (spaceId: string) => `space_id=${encodeURIComponent(spaceId)}`;

export function fetchRuleDocument(
  docId: string,
  spaceId: string,
  signal?: AbortSignal,
): Promise<Result<RuleDocumentView>> {
  return call(
    `/v1/studio/rules/documents/${encodeURIComponent(docId)}/passages?${q(spaceId)}`,
    { signal },
    "The file could not be opened. Try again.",
  );
}

export function listRules(
  spaceId: string,
  offset = 0,
  signal?: AbortSignal,
): Promise<Result<{ rules: ProposedRule[]; total: number }>> {
  return call(
    `/v1/studio/rules?${q(spaceId)}&offset=${offset}`,
    { signal },
    "The rules could not be loaded. Try again.",
  );
}

export type UploadReceipt = { doc_id: string; filename: string; version: number; message: string };

export function uploadRuleDocument(spaceId: string, file: File): Promise<Result<UploadReceipt>> {
  const form = new FormData();
  form.append("file", file, file.name);
  return call(
    `/v1/studio/rules/documents?${q(spaceId)}`,
    { method: "POST", body: form },
    `${file.name} could not be uploaded. Try again.`,
  );
}

export function changeRule(
  ruleId: string,
  action: "approve" | "withdraw",
): Promise<Result<ProposedRule>> {
  return call(
    `/v1/studio/rules/${encodeURIComponent(ruleId)}/${action}`,
    { method: "POST" },
    "The change was refused. Reload and try again.",
  );
}

export function reviseRule(ruleId: string, quote: string): Promise<Result<ProposedRule>> {
  return call(
    `/v1/studio/rules/${encodeURIComponent(ruleId)}/revise`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quote }),
    },
    "The change was refused. Reload and try again.",
  );
}

export const STATUS_WORDS: Record<string, string> = {
  proposed: "Waiting for approval",
  approved: "Approved",
  withdrawn: "Withdrawn",
  replaced: "Replaced by a newer wording",
  retired: "From an older version of the file",
};
