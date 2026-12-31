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
  /** Rules the answer said it applied and the executed query did not. */
  rules_not_used?: unknown;
  /** Rules sent and named by the check whose effect on the rows was not proven. */
  rules_unproven?: unknown;
  /** More than 12 approved rules: how many were not sent, and which. */
  rules_left_out?: unknown;
};

/** A rule left out of an ask, which the person can name for the next one. */
export type LeftOutRule = { rule_id: string; file: string; location: string; short: string };

/** "N approved rules were not looked at for this answer." and the rules, or null. */
export function leftOut(
  env: RuleFields | null | undefined,
): { count: number; message: string; rules: LeftOutRule[] } | null {
  const raw = env?.rules_left_out;
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const count = typeof r.count === "number" ? r.count : 0;
  if (count <= 0) return null;
  const rules = (Array.isArray(r.rules) ? r.rules : []).flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const x = item as Record<string, unknown>;
    if (!text(x.rule_id)) return [];
    return [{ rule_id: text(x.rule_id), file: text(x.file), location: text(x.location), short: text(x.short) }];
  });
  const message =
    text(r.message) ||
    (count === 1
      ? "1 approved rule was not looked at for this answer."
      : `${count} approved rules were not looked at for this answer.`);
  return { count, message, rules };
}

/** The rule's text cut at a word, for the one line under the figure. */
export function shortQuote(quote: string, width = 90): string {
  const flat = quote.split(/\s+/).filter(Boolean).join(" ");
  if (flat.length <= width) return flat;
  const cut = flat.slice(0, width - 1);
  const at = cut.lastIndexOf(" ");
  return `${(at > width / 2 ? cut.slice(0, at) : cut).trimEnd()}…`;
}

export const NO_RULE_LINE = "No approved company rule was used.";

/** A rule that waits for the steward: not approved yet, or one of two plans for one matter. */
export function isWaiting(rule: Pick<ProposedRule, "status" | "disputed_with">): boolean {
  return rule.status === "proposed" || (rule.disputed_with?.length ?? 0) > 0;
}

/** The rules the list shows: one file, and only those waiting, when asked. */
export function shownRules<T extends Pick<ProposedRule, "doc_id" | "status" | "disputed_with">>(
  rules: T[],
  file: string,
  waitingOnly: boolean,
): T[] {
  return rules.filter((r) => (!file || r.doc_id === file) && (!waitingOnly || isWaiting(r)));
}

/** Today on this computer, as YYYY-MM-DD: the local day, never the UTC one. */
export function localToday(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/**
 * The one line under the figure, outside Details. Used: "Company rule used: <short
 * text>, <file>, <place>". Not proven: "Company rule sent, not proven to be used: ...".
 * Rules were in play and none was used: "No approved company rule was used." Null
 * when the envelope carries no rule fields (flag off) or the answer has no figure.
 */
export function answerRuleLine(
  env: (RuleFields & { abstained?: unknown }) | null | undefined,
): { kind: "used" | "unproven" | "none"; text: string; rules: RuleCitationItem[] } | null {
  if (!env || env.abstained === true) return null;
  const used = ruleCitations(env);
  const place = (r: RuleCitationItem) =>
    [shortQuote(r.quote), r.file, r.location].filter(Boolean).join(", ");
  if (used.length > 0) {
    const more = used.length > 1 ? ` and ${used.length - 1} more` : "";
    return { kind: "used", text: `Company rule used: ${place(used[0])}${more}`, rules: used };
  }
  const unproven = ruleCitations({ rules: env.rules_unproven });
  if (unproven.length > 0) {
    const more = unproven.length > 1 ? ` and ${unproven.length - 1} more` : "";
    return {
      kind: "unproven",
      text: `Company rule sent, not proven to be used: ${place(unproven[0])}${more}`,
      rules: unproven,
    };
  }
  if (typeof env.rules_note === "string" && env.rules_note) {
    return { kind: "none", text: NO_RULE_LINE, rules: [] };
  }
  return null;
}

export type ProposedRule = RuleCitationItem & {
  status: string;
  version: number;
  approved_by?: string;
  current_file?: boolean;
  /** The passages just before and after, so the steward sees the rule in its place. */
  before?: string;
  after?: string;
  /** A rule that counts from a later day, or stops on a later day. */
  starts_at?: string;
  ends_at?: string;
  /** Said before approval: no model compared this rule with the approved ones. */
  not_compared?: string;
  /** Another planned rule for the same matter: the steward keeps one of the two. */
  disputed_with?: string[];
  /** Said after approval, for the same reason. */
  note?: string;
};

export type RuleFile = { doc_id: string; file: string; version: number };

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

/** Rules on the envelope the answer named and the executed query did not apply. */
export function notUsedCitations(env: RuleFields | null | undefined): RuleCitationItem[] {
  return ruleCitations({ rules: env?.rules_not_used });
}

/** "Not used in this answer: “line” (file, place)". */
export function notUsedLine(rules: Pick<RuleCitationItem, "file" | "location" | "quote">[]): string {
  const each = rules.map((r) => `“${r.quote}” (${r.location ? `${r.file}, ${r.location}` : r.file})`);
  return `Not used in this answer: ${each.join("; ")}`;
}

/** The day part of a stored time, for "from 5 January 2027". The server writes the
 * time in the company's time zone, so its own date is the day the steward chose. */
export function dayWords(iso: string | undefined): string {
  if (!iso) return "";
  const day = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(day.getTime())) return iso.slice(0, 10);
  return day.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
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

/** A refusal keeps its code and fields, so the page can ask the steward to choose. */
export type Refusal = { ok: false; error: string; status?: number; detail?: Record<string, unknown> };
type Result<T> = { ok: true; value: T } | Refusal;

async function call<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<Result<T>> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, init);
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    return { ok: false, error: OFFLINE };
  }
  if (!res.ok) {
    const copy = res.clone();
    let detail: Record<string, unknown> | undefined;
    try {
      const body = (await copy.json()) as { detail?: unknown };
      if (body?.detail && typeof body.detail === "object") detail = body.detail as Record<string, unknown>;
    } catch {
      /* not JSON */
    }
    return { ok: false, error: await refusalSentence(res, fallback), status: res.status, detail };
  }
  return { ok: true, value: (await res.json()) as T };
}

/** The two texts a conflict carries: the rule being approved and the live ones it contradicts. */
export type RuleConflictDetail = {
  message: string;
  newRule: ProposedRule;
  live: ProposedRule[];
  canKeepBoth: boolean;
  /** Sent back with the choice: it acts on exactly the rules the steward saw. */
  shown: string[];
  compared: string[];
};

function ids(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

export function ruleConflict(res: Refusal): RuleConflictDetail | null {
  const d = res.detail;
  if (!d || d.code !== "rule_conflict" || !d.new || !Array.isArray(d.live)) return null;
  const live = d.live as ProposedRule[];
  return {
    message: res.error,
    newRule: d.new as ProposedRule,
    live,
    canKeepBoth: d.can_keep_both === true,
    shown: Array.isArray(d.shown) ? ids(d.shown) : live.map((r) => r.rule_id),
    compared: ids(d.compared),
  };
}

/** PDF pages with no text, which the steward must agree to leave out. */
export function pagesWithoutText(res: Refusal): number[] | null {
  const d = res.detail;
  if (!d || d.code !== "document_pages_without_text" || !Array.isArray(d.pages)) return null;
  return d.pages.filter((p): p is number => typeof p === "number");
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
): Promise<
  Result<{ rules: ProposedRule[]; total: number; files?: RuleFile[]; today?: string }>
> {
  return call(
    `/v1/studio/rules?${q(spaceId)}&offset=${offset}`,
    { signal },
    "The rules could not be loaded. Try again.",
  );
}

export type UploadReceipt = { doc_id: string; filename: string; version: number; message: string };

export type UploadChoice = {
  /** The earlier file in this Space that this one is a newer version of. */
  replaces?: string;
  /** The steward agreed to leave out PDF pages that have no text. */
  pagesLeftOut?: boolean;
};

export function uploadRuleDocument(
  spaceId: string,
  file: File,
  choice: UploadChoice = {},
): Promise<Result<UploadReceipt>> {
  const form = new FormData();
  form.append("file", file, file.name);
  let extra = "";
  if (choice.replaces) extra += `&replaces=${encodeURIComponent(choice.replaces)}`;
  if (choice.pagesLeftOut) extra += "&pages_left_out=true";
  return call(
    `/v1/studio/rules/documents?${q(spaceId)}${extra}`,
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

/** Approve after the steward chose which rule counts, and from which day. */
export function approveWithChoice(
  ruleId: string,
  resolve: "use_new" | "keep_old" | "keep_both",
  starts?: string,
  seen?: Pick<RuleConflictDetail, "shown" | "compared">,
): Promise<Result<ProposedRule>> {
  return call(
    `/v1/studio/rules/${encodeURIComponent(ruleId)}/approve`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        resolve,
        starts: starts || null,
        shown: seen ? seen.shown : null,
        compared: seen ? seen.compared : null,
      }),
    },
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
  replaced: "Replaced by another rule",
  retired: "From an older version of the file",
};
