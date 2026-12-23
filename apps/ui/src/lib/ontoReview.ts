/** Ontology review and DMS's own objects (dms#283, dms#280). Off, every call is a 404. */

export type ReviewKind = "object" | "link" | "measure";

export type OwnProperty = {
  name: string;
  type: "text" | "number" | "date" | "yes_no" | "link";
  title?: string;
  required?: boolean;
  min?: number | null;
  max?: number | null;
  choices?: string[];
  to?: string;
  one_to_one?: boolean;
};

export type OwnRule = {
  name: string;
  text: string;
  block_when: { left: Record<string, unknown>; op: string; right?: Record<string, unknown> }[];
  on?: string[];
};

export type ReviewItem = {
  item_id: string;
  kind: ReviewKind;
  status: "proposed" | "approved" | "revoked";
  title: string;
  description: string;
  from_model: boolean;
  fits: boolean;
  says: string;
  evidence: string[];
  example: string;
  warning: string;
  not_used?: string;
  from?: string;
  to?: string;
  on?: string;
  key?: string[];
  own?: boolean;
  own_properties?: OwnProperty[];
  rules?: OwnRule[];
  formula?: string;
  counted_on?: string;
  as_of?: string;
  unit?: string;
  synonyms?: string[];
  date_columns?: string[];
};

export type ReviewBody = {
  space_id: string;
  waiting: number;
  confirmed: number;
  items: ReviewItem[];
  tables_without_object: string[];
  actions: boolean;
};

export type RunField = { name: string; before: unknown; after: unknown };
export type RunChange = {
  type: string;
  title: string;
  key: Record<string, string>;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  fields: RunField[];
};
export type OntoRun = {
  id: string;
  status: "waiting" | "applied" | "refused" | "declined";
  changes: RunChange[];
  created_at: string;
  decided_at: string;
  reason_text: string;
  approval_ref: string;
  undo_of: string;
  undone_by: string;
};
export type Thing = {
  key: Record<string, string>;
  source: Record<string, unknown>;
  own: Record<string, unknown>;
};
export type ThingsBody = {
  type: string;
  own: boolean;
  key: string[];
  properties: OwnProperty[];
  things: Thing[];
  more: boolean;
};

export type NotConfirmed = {
  reason: string;
  kind: ReviewKind | "other";
  words: string;
  from: string;
  to: string;
  can_propose: boolean;
  waiting: boolean;
};
export type OntologyUsed = {
  objects: { title: string }[];
  links: { from: string; to: string; on: string; title: string }[];
  measures: { title: string; description: string; formula: string; counted_on: string; latest: string }[];
};

/** The server's own sentence, never a code or a status. */
export function refusalText(body: string): string {
  try {
    const detail = (JSON.parse(body) as { detail?: unknown }).detail;
    if (detail && typeof detail === "object") {
      const message = (detail as { message?: unknown }).message;
      if (typeof message === "string" && message) return message;
      if ((detail as { code?: unknown }).code === "ledger_append_failed")
        return "The ledger did not take the entry, so nothing was changed. Try again in a minute.";
    }
    if (detail === "steward_grant_required") return "Only a steward of this Space can do that.";
  } catch {
    /* not JSON */
  }
  return "That did not work, and nothing was changed.";
}

const BASE = "/api/v1/ontology";

async function send<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(refusalText(await res.text()));
  return (await res.json()) as T;
}

async function read<T>(path: string, params: Record<string, string>, signal?: AbortSignal) {
  const res = await fetch(`${BASE}${path}?${new URLSearchParams(params)}`, { signal });
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(refusalText(await res.text()));
  return (await res.json()) as T;
}

/** The review, or null for any other body. The page around it must never fall with it. */
export function reviewBody(raw: unknown): ReviewBody | null {
  return raw && Array.isArray((raw as Partial<ReviewBody>).items) ? (raw as ReviewBody) : null;
}

/** Null while the page is switched off on the server. */
export const fetchReview = async (space: string, signal?: AbortSignal) =>
  reviewBody(await read<unknown>("/review", { space_id: space }, signal));

export type ProposeResult = {
  status: string;
  reason?: string;
  measures_by?: string;
  found: Partial<Record<ReviewKind, number>>;
};
export const proposeAll = (space: string) =>
  send<ProposeResult>("/review/propose", { space_id: space });
export const proposeNeed = (space: string, need: NotConfirmed) =>
  send<ProposeResult>("/review/need", {
    space_id: space,
    kind: need.kind,
    words: need.words,
    from_object: need.from,
    to_object: need.to,
  });
export const writeMeasure = (space: string, body: Record<string, string>) =>
  send<ProposeResult>("/review/measure", { space_id: space, ...body });
export const decideItem = (
  space: string,
  id: string,
  decision: "confirm" | "refuse",
  changes: Record<string, string> = {},
) => send(`/review/items/${encodeURIComponent(id)}`, { space_id: space, decision, changes });

export const fetchThings = (space: string, type: string, find: string, signal?: AbortSignal) =>
  read<ThingsBody>("/things", { space_id: space, type, find }, signal);
export const fetchRuns = (space: string, signal?: AbortSignal) =>
  read<{ runs: OntoRun[] }>("/things/runs", { space_id: space }, signal);
export const declareType = (space: string, id: string, props: OwnProperty[], rules: OwnRule[]) =>
  send(`/things/types/${encodeURIComponent(id)}`, {
    space_id: space,
    own_properties: props,
    rules,
  });
export const addType = (space: string, title: string, key: string) =>
  send("/things/types", { space_id: space, title, key });
export const proposeRun = (space: string, steps: Record<string, unknown>[]) =>
  send<OntoRun>("/things/runs", { space_id: space, steps });
export const applyRun = (space: string, id: string, approvalRef: string) =>
  send<OntoRun>(`/things/runs/${id}/apply`, { space_id: space, approval_ref: approvalRef });
export const declineRun = (space: string, id: string) =>
  send<OntoRun>(`/things/runs/${id}/decline`, { space_id: space });
export const undoRun = (space: string, id: string) =>
  send<OntoRun>(`/things/runs/${id}/undo`, { space_id: space });

/** What one press may confirm: things, then links, that fit and carry no warning.
 *  A figure is always confirmed by itself, because only a person knows what it should mean. */
export function confirmTogether(items: ReviewItem[]): ReviewItem[] {
  const ready = items.filter(
    (i) => i.status === "proposed" && i.fits && !i.warning && i.kind !== "measure",
  );
  return [...ready.filter((i) => i.kind === "object"), ...ready.filter((i) => i.kind === "link")];
}

export function valueText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "blank";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "string" && value.startsWith("{")) {
    try {
      return Object.values(JSON.parse(value) as Record<string, string>).join(", ");
    } catch {
      return value;
    }
  }
  return String(value);
}

/** The steps for one changed form: only what differs, and links on their own. */
export function changeSteps(
  type: string,
  thing: Thing,
  form: Record<string, string>,
  props: OwnProperty[],
  parentKeys: Record<string, string[]>,
): Record<string, unknown>[] {
  const at = { type, key: thing.key };
  const set: Record<string, unknown> = {};
  const links: Record<string, unknown>[] = [];
  for (const p of props) {
    if (!(p.name in form)) continue;
    const old = thing.own[p.name];
    const typed = form[p.name].trim();
    if (typed === (old === undefined ? "" : p.type === "link" ? valueText(old) : String(old)))
      continue;
    if (p.type === "link") {
      if (old !== undefined) links.push({ action: "unlink", ...at, link: p.name });
      if (typed) {
        const parts = typed.split(",").map((x) => x.trim());
        const names = parentKeys[p.to ?? ""] ?? [];
        const to = Object.fromEntries(names.map((n, i) => [n, parts[i] ?? ""]));
        links.push({ action: "link", ...at, link: p.name, to });
      }
    } else if (p.type === "yes_no") set[p.name] = typed === "" ? null : typed === "true";
    else set[p.name] = typed === "" ? null : typed;
  }
  return [...(Object.keys(set).length ? [{ action: "change", ...at, set }] : []), ...links];
}
