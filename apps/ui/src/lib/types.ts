import type { NotConfirmed, OntologyUsed } from "./ontoReview";
/** Answer envelope — architecture §4.7 */

import type { ConstraintStage } from "./constraintTrace";

export type BadgeKind =
  | "L0_CERTIFIED"
  | "L1_GOVERNED_METRIC"
  | "L2_VALIDATED"
  | "L2_ANOMALOUS"
  | "AI_SQL_RAN"
  | "ABSTAIN";

export type ConfidenceLabel = "verified" | "checked" | "unsure";

export type AnswerConfidence = {
  label: ConfidenceLabel;
  /** Measured selective accuracy of this label. null when not yet measured. */
  score: number | null;
  /** Exact measured count, e.g. "38/40". null when not yet measured. */
  measured?: string | null;
  reasons: string[];
};

export type AnswerValue = {
  id: string;
  value: number;
  unit?: string;
  label: string;
};

export type ContributingSource = {
  ref_id: string;
  container: string;
  member?: string;
  kind: "xlsx" | "csv" | "sql" | "parquet" | "pdf" | "api";
  row_count: number;
  contribution: number;
  origin_uri?: string;
  /** Doc-RAG chunk excerpt — not SQL row drillthrough */
  snippet?: string;
  chunk_index?: number;
  space_id?: string;
  /** Lake provenance (SQLSRC-05). Distinct from kind (xlsx/csv/sql/...). */
  extracted_at?: string | null;
  source_kind?: "sql" | "file" | null;
};

export type ChartSpec = {
  kind: "bar" | "hbar" | "line" | "bignum";
  x?: string;
  y?: string;
  title?: string;
  /** bignum only — scalar already present in rows */
  value?: number | string;
  label?: string;
};

export type AuditReceiptPart = {
  status: "rows" | "filters" | "abstain" | "none" | "na";
  why: string;
  row_count?: number;
  rows?: Record<string, unknown>[];
  reasons?: { kind: string; detail: string }[];
  abstained?: boolean;
  badge?: string;
};

export type AuditReceipt = {
  include: AuditReceiptPart;
  exclude: AuditReceiptPart;
  unsure: AuditReceiptPart;
};

/** One reading the user can run. The text is the envelope's label, not a local phrase. */
export type ClarifyReading = {
  reading_id: string;
  label: string;
  /** Column or metric this choice uses. Set on an ask-back choice. */
  uses?: string;
  /** reading runs stored SQL. connect and define keep the plan and do not recompute. */
  kind?: "reading" | "connect" | "define";
};

/** R1-CLARIFY-01 block. Absent on every envelope the server does not ask back. */
export type ClarifyBlock = {
  clarify_id: string;
  question: string;
  readings: ClarifyReading[];
};

export type GrantedSpace = {
  id: string;
  name: string;
};

/** UX-GRANT-DATA-01. One ranked reading on a grant ask-back. Never a result row. */
export type AccessCandidate = {
  id: string;
  kind: "column" | "measure";
  name: string;
  table: string;
  column: string;
  source: string;
  /** Already granted to this Space: a pick re-asks narrowed to this table. */
  granted: boolean;
  /** Ungranted and listed by a connected source: a steward may allow it. */
  can_grant: boolean;
};

/**
 * R2-GRANT-POLICY-01. can_request is true only when the access route exists.
 * UX-GRANT-DATA-01 (DMS_GRANT_ASKBACK=1) adds the optional fields below. With a
 * token and 1 to 3 candidates, granted_in_spaces may be empty.
 */
export type AccessNeeded = {
  table: string;
  granted_in_spaces: GrantedSpace[];
  can_request: boolean;
  /** "grant": the table is not shared. "define": shared, no measure declared. */
  kind?: "grant" | "define";
  column?: string;
  source?: string;
  /** What the question needs, in words. */
  measure?: string;
  /** Proposed, never run. */
  formula?: string;
  /** Proposed, never run. */
  sql_preview?: string;
  candidates?: AccessCandidate[];
  token?: string;
};

export type AnswerEnvelope = {
  answer_id: string;
  /** DMS_ONTO_ASK. What a confirmed answer rests on, or what the question still needs. */
  ontology_used?: OntologyUsed | null;
  not_confirmed?: NotConfirmed | null;
  plan_origin?: string | null;
  text: string;
  values: AnswerValue[];
  badge: BadgeKind;
  /** DMS-CALIB-01. verified / checked / unsure, with reasons. */
  confidence?: AnswerConfidence;
  /** Phase 0 — must lockstep with badge===ABSTAIN */
  abstained?: boolean;
  sql_used?: string;
  assumptions: string[];
  as_of: string;
  contributing_sources: ContributingSource[];
  drillthrough_token?: string;
  audit_id?: string;
  ask_mode?: "demo" | "live";
  demo_fallback_used?: boolean;
  /** E6 — required when demo_fallback_used is true */
  demo_fallback_banner?: boolean;
  space_id?: string | null;
  rows?: Record<string, unknown>[];
  chart?: ChartSpec;
  suggestions?: string[];
  grounded_tables?: string[];
  /** CCA-01 stage trace, when the cascade path ran. Absent means no cascade,
   *  which is not the same as every stage passing. */
  constraint_trace?: ConstraintStage[];
  /** ONTOLOGY-AUDIT-01 include / exclude / unsure receipt. Never COMPLETE. */
  audit_receipt?: AuditReceipt;
  /** Insights copy-through. Absent, null, or blank is not a model name. */
  served_model?: string | null;
  /** Named abstain when the writer set it. Other names live in assumptions. */
  abstain_reason?: string | null;
  /** Lane that served this answer. "document" is a Cortex answer cited from
   *  the Space's documents: no SQL ran. */
  route?: string | null;
  /** Set when the ladder ended without a checked answer and the user can confirm. */
  reconfirm?: {
    reason_code: string;
    reason_text: string;
    suggested_question: string;
    token: string;
    definition?: string;
  } | null;
  /** Present only when DMS asks the user to pick a reading. */
  clarify?: ClarifyBlock | null;
  /** Present only when the table is not shared with this Space. */
  access_needed?: AccessNeeded | null;
  /** Set only when DMS_SELL_PROFILE is the digit 1. */
  sell_profile?: boolean;
  sell_checks?: string[];
  sell_row_cap?: number;
  chart_spec?: unknown;
};

export type SpaceSummary = {
  id: string;
  name: string;
  source_count: number;
  member_count: number;
};

export type AppRole = "viewer" | "steward" | "admin";

export type NavId =
  | "business"
  | "chat"
  | "context"
  | "spaces"
  | "library"
  | "studio"
  | "ontology"
  | "amend"
  | "audit"
  | "trust"
  | "rules"
  | "runs"
  | "admin";

/* ── Ontology — the shared vocabulary, authored in Cortex, rendered here ── */

export type OntologyProperty = {
  name: string;
  type: string;
  /** false = withheld from the agent (was semantic_layer sensitive_columns) */
  agent_visible: boolean;
  /** The stored column behind the property (124c: the tag target). */
  column?: string;
};

export type OntologyObject = {
  id: string;
  description: string;
  primary_key: string;
  /** The stored relation the object reads, when known (124c: the tag target). */
  relation?: string | null;
  properties: OntologyProperty[];
  property_count: number;
  sensitive_count: number;
  metric_ids: string[];
};

export type OntologyLink = {
  id: string;
  from_object: string;
  from_property: string;
  to_object: string;
  to_property: string;
  cardinality: string;
};

export type OntologyAction = {
  id: string;
  /** "tool" = invocable governed write · "event" = registered ledger event */
  kind: string;
  description: string;
  ledger_event_type: string;
  object_type: string | null;
  required_role: string | null;
  requires_confirm: boolean;
  params: string[];
};

export type OntologyFunction = {
  id: string;
  description: string;
  module: string;
  callable: string;
};

export type OntologyMetric = {
  id: string;
  kind: string;
  synonyms: string[];
  result_columns: string[];
  params: string[];
  object_types: string[];
  sql: string;
};

export type OntologyCounts = {
  object_types: number;
  properties: number;
  sensitive_properties: number;
  link_types: number;
  action_types: number;
  action_tools: number;
  action_events: number;
  functions: number;
  metrics: number;
};

export type OntologyGraphNode = {
  id: string;
  label: string;
  description: string;
  primary_key: string;
  property_count: number;
  sensitive_count: number;
  metric_count: number;
  degree: number;
};

export type OntologyGraphEdge = {
  id: string;
  source: string;
  target: string;
  source_property: string;
  target_property: string;
  cardinality: string;
};

/** An ontology read with no store rows is `ok: false` plus a named reason. */
export type Degradable = { ok: boolean; error?: string; hint?: string; reason?: string };

export type OntologySummary = Degradable & {
  pack?: string;
  space_id?: string;
  source?: string;
  counts?: OntologyCounts;
  objects_without_metrics?: string[];
};

export type OntologyBundle = {
  summary: OntologySummary;
  objects: OntologyObject[];
  links: OntologyLink[];
  actions: OntologyAction[];
  functions: OntologyFunction[];
  metrics: OntologyMetric[];
  graph: { nodes: OntologyGraphNode[]; edges: OntologyGraphEdge[] };
};

/* ── A Space's derived ontology — the shape space_ontology.ontology_view builds ── */

export type SpaceOntologyViolation = { check: string; subject: string; detail: string };

export type SpaceOntologyObject = {
  name: string;
  source_table: string;
  key: string[];
  attributes: { name: string; type: string }[];
  status: "verified" | "unverified";
  violations: SpaceOntologyViolation[];
};

export type SpaceOntologyLink = {
  name: string;
  from: string;
  from_columns: string[];
  to: string;
  to_columns: string[];
  cardinality: string | null;
  max_fanout: number | null;
  status: "verified" | "unverified";
  violations: SpaceOntologyViolation[];
};

export type SpaceOntologyView = {
  version_id: string;
  version_status: string;
  /** false for a proposed version: it is shown, but it does not answer yet. */
  answers_asks: boolean;
  source: { kind: string; host: string; database: string; schema: string };
  measured_at: string;
  verified: boolean;
  objects: SpaceOntologyObject[];
  links: SpaceOntologyLink[];
  measures: unknown[];
  measures_note: string;
};

export type SpaceOntologyBody = {
  space_id: string;
  derived: boolean;
  ontologies?: SpaceOntologyView[];
  reason?: string;
};

/* ── Trust — the evidence behind the badges ── */

export type TrustTotals = {
  total?: number;
  correct?: number;
  wrong?: number;
  abstain?: number;
  error?: number;
  pass?: number;
  fail?: number;
  robustness?: number;
  envelope_errors?: number;
};

export type TrustRun = {
  id: string;
  label: string;
  proves: string;
  present: boolean;
  file: string;
  generated_at?: string | null;
  mode?: string | null;
  totals?: TrustTotals;
  passed?: boolean | null;
  threshold_violations?: unknown[];
  rates?: { correct?: number | null; wrong?: number | null; abstain?: number | null; error?: number | null };
  by_category?: Record<string, TrustTotals>;
  tiers?: Record<string, TrustTotals>;
  corpus?: CorpusSizes;
};

export type TrustClaim = {
  statement: string;
  supported: boolean;
  blockers: string[];
  /** Human-verified items only — the denominator the claim may use. */
  corpus_n?: number;
  /** Everything scored, verified or not. Never a substitute for corpus_n. */
  corpus_expanded_n?: number;
  corpus_unverified_n?: number;
  corpus_target?: number;
  confidently_wrong?: number;
  phase?: string;
};

export type CorpusSizes = {
  expanded_n: number;
  claim_n: number;
  seed_n: number;
  unverified_n: number;
  claim_totals?: TrustTotals;
  expanded_totals?: TrustTotals;
};

export type AskPathScore = {
  kind?: string;
  pack: string;
  precision_on_answered: number;
  coverage_pct: number;
  correct: number;
  answered: number;
  wrong: number;
  total: number;
  abstained?: number;
  passed: boolean;
};

export type TrustSummary = Degradable & {
  thresholds?: Record<string, unknown>;
  runs?: Record<string, TrustRun>;
  claim: TrustClaim;
  ask_path?: AskPathScore[];
  empty?: boolean;
  empty_title?: string;
  how_to_run?: string;
};

export type TrustRunDetailItem = {
  id?: string;
  category?: string;
  persona?: string;
  outcome?: string;
  route?: string;
  question?: string;
  raw_question?: string;
  detail?: string;
  sql_used?: string;
};

/* ── Runs and Admin — durable state, or an honest empty ── */

export type RunRecord = {
  id: string;
  kind: "ingest" | "query" | "pipeline_failure";
  status: string;
  created_at: string | null;
  space_name: string | null;
  detail: string;
  ledger_seq?: number | null;
  reasons: { file: string; reason: string; fix: string }[];
  question?: string;
  stage?: string;
  reason?: string;
};

export type RunsBody = {
  configured: boolean;
  hint?: string;
  runs: RunRecord[];
  counts?: Record<string, number>;
};

export type AdminOverview = {
  configured: boolean;
  hint?: string;
  tenant_id: string;
  actor_role: string;
  users: { id: string; email: string; display_name: string | null; role: string; department: string | null }[];
  departments: { id: string; name: string }[];
  roles: { name: string; description: string | null }[];
  grants: {
    id: string;
    resource_kind: string;
    resource_id: string;
    permission: string;
    principal: string;
    principal_kind: string;
  }[];
  pools: { id: string; name: string; kind: string; config: Record<string, unknown> }[];
};

export type LibrarySource = {
  id: string;
  kind: string;
  ref: string;
  scope: string;
  space_id: string | null;
  space_name: string | null;
};
