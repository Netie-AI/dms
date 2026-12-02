/** Steward draft and knowledge calls. New Studio calls live here, not in api.ts. */

export type OntologyEvidence = {
  child_distinct?: number;
  matched_parent_keys?: number;
  coverage?: number;
  max_fanout?: number;
};

export type OntologyDraftItem = {
  id: string;
  version_id: string;
  kind: string;
  payload: Record<string, unknown>;
  status: string;
  source: string;
  provenance: Record<string, unknown>;
  created_by: string;
  approved_by: string | null;
  approval_ref: string | null;
  ts: string;
};

export type OntologyDiff = {
  version_id: string | null;
  proposed_only: OntologyDraftItem[];
  approved_only: OntologyDraftItem[];
  changed: OntologyDraftItem[];
  same: OntologyDraftItem[];
};

export type ReadyJoinCandidate = {
  id: string;
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  origin: string;
  status: string;
  needs_confirm: boolean;
  value_support: boolean;
};

export type KnowledgeNote = {
  note_id: string;
  space_id: string;
  body: string;
  sql_fragment: string;
  status: string;
  version: number;
  supersedes: string;
  created_at: string;
  approved_at: string;
  actor: string;
  approved_by: string;
  revoked_at: string;
};

export class StewardApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  constructor(status: number, code: string | null, message: string) {
    super(message);
    this.name = "StewardApiError";
    this.status = status;
    this.code = code;
  }
}

function detailCode(body: unknown): string | null {
  if (typeof body === "string" && body.trim()) return body.trim();
  if (!body || typeof body !== "object") return null;
  const row = body as Record<string, unknown>;
  const inner = row.detail !== undefined ? row.detail : row;
  if (typeof inner === "string" && inner.trim()) return inner.trim();
  if (inner && typeof inner === "object") {
    const rec = inner as Record<string, unknown>;
    if (typeof rec.code === "string" && rec.code.trim()) return rec.code.trim();
    if (typeof rec.detail === "string" && rec.detail.trim()) return rec.detail.trim();
  }
  return null;
}

/** Plain next action. Never a raw server body. */
export function stewardRefusal(status: number, body: unknown): string {
  const code = detailCode(body);
  if (status === 403 || code === "steward_grant_required") {
    return "This screen is for a steward. Sign in as the steward, then try again.";
  }
  if (code === "onto_confirm_off") {
    return "Approve each item. Version approve is not on for this install.";
  }
  if (code === "ready_joins_disabled" || code === "ready_guide_disabled") {
    return "Join confirm is not on. Ask the FDE to enable guided joins, then confirm each link.";
  }
  if (code === "join_unknown") {
    return "That join is not on the list. Refresh, then confirm the links that are still waiting.";
  }
  if (code === "ontology_item_not_found" || code === "ontology_version_not_found" || code === "note_not_found") {
    return "That item is gone. Refresh the list.";
  }
  if (code === "note_not_proposed") {
    return "That note is not waiting for approval. Refresh the list.";
  }
  if (code === "space_id_required") {
    return "Pick a Space first. The draft for that Space will appear here.";
  }
  if (status === 404) {
    return "This step is not on for this install. Ask the FDE to turn on guided setup, then try again.";
  }
  if (status === 409) {
    return "The Space is not ready for this step yet. Finish connect and grants first.";
  }
  return "The draft could not be updated. Refresh, or ask the FDE to check that Studio can reach the API.";
}

export function loadRefusal(): string {
  return "The draft could not be loaded. Refresh, or ask the FDE to check that Studio can reach the API.";
}

export function knowledgeLoadRefusal(): string {
  return "The notes could not be loaded. Refresh, or ask the FDE to check that Studio can reach the API.";
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

function asNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

/** Evidence fields as the API returns them. Nested `evidence` wins, then the payload. */
export function evidenceFromPayload(payload: Record<string, unknown>): OntologyEvidence {
  const nested = asRecord(payload.evidence);
  const src = { ...payload, ...nested };
  const matched =
    asNumber(src.matched_parent_keys) ??
    asNumber(src.matched_keys) ??
    asNumber(src.matched);
  const fanout = asNumber(src.max_fanout) ?? asNumber(src.fanout);
  return {
    child_distinct: asNumber(src.child_distinct),
    matched_parent_keys: matched,
    coverage: asNumber(src.coverage),
    max_fanout: fanout,
  };
}

function payloadFlag(payload: Record<string, unknown>, key: string): boolean {
  return payload[key] === true || payload[key] === "bridge";
}

/**
 * The decision a steward still owes on an unverified link.
 * Uses status and evidence numbers the API already returned. Does not classify names.
 */
export function joinDecisionNeeded(item: OntologyDraftItem): string | null {
  if (item.kind !== "link") return null;
  const payload = asRecord(item.payload);
  const evidence = evidenceFromPayload(payload);
  const parts: string[] = [];
  if (typeof evidence.coverage === "number" && evidence.coverage < 1) {
    parts.push(
      `Dirty key: coverage is ${evidence.coverage}. Some child keys do not match a parent. Confirm only if that is expected.`,
    );
  }
  if (typeof evidence.max_fanout === "number" && evidence.max_fanout > 1) {
    parts.push(
      `Many-to-one: max fan-out is ${evidence.max_fanout}. Confirm only if a parent may have many children.`,
    );
  }
  if (payloadFlag(payload, "bridge") || payload.shape === "bridge") {
    parts.push("Bridge: this link is a many-to-many bridge. Confirm only if that is the intended grain.");
  }
  const unverified = payload.status === "unverified" || payload.verified === false;
  if (unverified && parts.length === 0) {
    return "This link is unverified. Decide whether it is a many-to-one, a dirty key you accept, or a bridge. Nothing is approved until you do.";
  }
  if (unverified || parts.length) return parts.join(" ");
  return null;
}

export function joinOriginCopy(origin: string): string {
  if (origin === "values") return "Inferred from matching values.";
  if (origin === "name_and_values") return "Inferred from a shared column name and matching values.";
  if (origin === "name") return "Inferred from a shared column name.";
  return origin ? `Origin: ${origin}.` : "This join still needs a steward decision.";
}

export function auditLine(verb: string, who: string | null | undefined, when: string | null | undefined): string | null {
  const name = (who ?? "").trim();
  const ts = (when ?? "").trim();
  if (!name && !ts) return null;
  return `${verb} by ${name || "unknown"} at ${ts || "unknown time"}`;
}

export function itemAuditLine(item: OntologyDraftItem): string | null {
  if (item.status === "approved") return auditLine("Approved", item.approved_by, item.ts);
  if (item.status === "revoked") {
    const who = typeof item.provenance.revoked_by === "string" ? item.provenance.revoked_by : null;
    return auditLine("Revoked", who, item.ts);
  }
  return auditLine("Proposed", item.created_by, item.ts);
}

export function noteAuditLine(note: KnowledgeNote): string | null {
  if (note.status === "approved") return auditLine("Approved", note.approved_by, note.approved_at);
  return auditLine("Proposed", note.actor, note.created_at);
}

function itemName(item: OntologyDraftItem): string {
  const payload = asRecord(item.payload);
  if (typeof payload.name === "string" && payload.name.trim()) return payload.name;
  if (item.kind === "link") {
    const fromObj = typeof payload.from_object === "string" ? payload.from_object : "";
    const toObj = typeof payload.to_object === "string" ? payload.to_object : "";
    const fromCols = Array.isArray(payload.from_columns) ? payload.from_columns.map(String).join(",") : "";
    const toCols = Array.isArray(payload.to_columns) ? payload.to_columns.map(String).join(",") : "";
    if (fromObj || toObj) return `${fromObj}.${fromCols} -> ${toObj}.${toCols}`;
  }
  return item.id;
}

export function draftItemLabel(item: OntologyDraftItem): string {
  return itemName(item);
}

async function readJson(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

async function send<T>(path: string, init: RequestInit, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { ...init, signal });
  } catch {
    throw new StewardApiError(0, null, init.method === "GET" ? loadRefusal() : stewardRefusal(0, null));
  }
  const body = await readJson(res);
  if (!res.ok) {
    throw new StewardApiError(res.status, detailCode(body), stewardRefusal(res.status, body));
  }
  return body as T;
}

export function ontologyDiffPath(spaceId?: string | null): string {
  const id = (spaceId ?? "").trim();
  const qs = id ? `?space_id=${encodeURIComponent(id)}` : "";
  return `/v1/ontology/data/diff${qs}`;
}

export function fetchOntologyDiff(spaceId?: string | null, signal?: AbortSignal): Promise<OntologyDiff> {
  return send<OntologyDiff>(ontologyDiffPath(spaceId), { method: "GET" }, signal);
}

export function approveOntologyItem(itemId: string, signal?: AbortSignal): Promise<OntologyDraftItem> {
  return send<OntologyDraftItem>(
    `/v1/ontology/data/items/${encodeURIComponent(itemId)}/approve`,
    { method: "POST" },
    signal,
  );
}

export function revokeOntologyItem(itemId: string, signal?: AbortSignal): Promise<OntologyDraftItem> {
  return send<OntologyDraftItem>(
    `/v1/ontology/data/items/${encodeURIComponent(itemId)}/revoke`,
    { method: "POST" },
    signal,
  );
}

export function approveOntologyVersion(
  versionId: string,
  signal?: AbortSignal,
): Promise<{ version_id: string; approved: number }> {
  return send<{ version_id: string; approved: number }>(
    `/v1/ontology/data/versions/${encodeURIComponent(versionId)}/approve`,
    { method: "POST" },
    signal,
  );
}

export function confirmReadyJoins(
  ids: string[],
  signal?: AbortSignal,
): Promise<{ confirmed: ReadyJoinCandidate[]; status: string }> {
  return send<{ confirmed: ReadyJoinCandidate[]; status: string }>(
    "/v1/ready/joins/confirm",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    },
    signal,
  );
}

/** Join candidates on the guided-setup body. 404 means the guide route is off. */
export async function fetchReadyJoins(signal?: AbortSignal): Promise<ReadyJoinCandidate[]> {
  let res: Response;
  try {
    res = await fetch("/api/v1/ready/guide", { signal });
  } catch {
    return [];
  }
  if (!res.ok) return [];
  const body = await readJson(res);
  const rows =
    body && typeof body === "object"
      ? (body as { join_candidates?: unknown }).join_candidates
      : null;
  return Array.isArray(rows) ? (rows as ReadyJoinCandidate[]) : [];
}

export function knowledgeListPath(spaceId: string): string {
  return `/v1/studio/knowledge?space_id=${encodeURIComponent(spaceId)}`;
}

export async function fetchKnowledgeNotes(
  spaceId: string,
  signal?: AbortSignal,
): Promise<KnowledgeNote[] | null> {
  const id = spaceId.trim();
  if (!id) return [];
  let res: Response;
  try {
    res = await fetch(`/api${knowledgeListPath(id)}`, { signal });
  } catch {
    throw new StewardApiError(0, null, knowledgeLoadRefusal());
  }
  if (res.status === 404) return null;
  const body = await readJson(res);
  if (!res.ok) {
    throw new StewardApiError(res.status, detailCode(body), stewardRefusal(res.status, body));
  }
  return Array.isArray(body) ? (body as KnowledgeNote[]) : [];
}

export function proposeKnowledgeNote(
  spaceId: string,
  body: string,
  sqlFragment?: string,
  signal?: AbortSignal,
): Promise<KnowledgeNote> {
  return send<KnowledgeNote>(
    "/v1/studio/knowledge",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        space_id: spaceId,
        body,
        ...(sqlFragment ? { sql_fragment: sqlFragment } : {}),
      }),
    },
    signal,
  );
}

export function approveKnowledgeNote(noteId: string, signal?: AbortSignal): Promise<KnowledgeNote> {
  return send<KnowledgeNote>(
    `/v1/studio/knowledge/${encodeURIComponent(noteId)}/approve`,
    { method: "POST" },
    signal,
  );
}

export function reviseKnowledgeNote(
  noteId: string,
  body: string,
  sqlFragment?: string,
  signal?: AbortSignal,
): Promise<KnowledgeNote> {
  return send<KnowledgeNote>(
    `/v1/studio/knowledge/${encodeURIComponent(noteId)}/revise`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        body,
        ...(sqlFragment ? { sql_fragment: sqlFragment } : {}),
      }),
    },
    signal,
  );
}
