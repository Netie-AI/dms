import { useEffect, useState } from "react";
import "./ActionConnectorsPanel.css";

const STATUS_PATH = "/api/v1/studio/action-connectors/status";
const LIST_PATH = "/api/v1/studio/action-connectors/list";
const PROPOSE_PATH = "/api/v1/studio/action-connectors/propose";
const AUDIT_PATH = "/api/v1/studio/action-connectors/audit";

export const TRACE_STEPS = [
  "DMS Evidence Check",
  "Policy & Spend Gate",
  "Human Confirmation / Secret Signing",
  "Audit Receipt Logged",
] as const;

export type ConnectorInfo = {
  connector_id: string;
  display_name: string;
  description: string;
};

export type TraceStep = {
  step: string;
  name: string;
  status: string;
  detail: string;
};

export type ProposalView = {
  proposal_id: string;
  payload: unknown;
  decision: string;
  policy_decision_reason: string;
  governed_trace: TraceStep[];
  digest: string;
  audit_record_id: string;
  amount?: number | null;
  reference_id?: string;
};

export type AuditRow = {
  audit_record_id: string;
  digest: string;
  timestamp?: string;
  decision?: string;
  event?: string;
  reference_id?: string;
};

export type PanelState = {
  connectors: ConnectorInfo[];
  connectorId: string;
  request: string;
  payloadText: string;
  evidenceText: string;
  proposal: ProposalView | null;
  audit: AuditRow[];
  busy: boolean;
  error: string;
  empty: string;
};

const IDLE_TRACE: TraceStep[] = TRACE_STEPS.map((name, index) => ({
  step: String(index + 1),
  name,
  status: "idle",
  detail: "Waiting to run.",
}));

export function idleState(): PanelState {
  return {
    connectors: [],
    connectorId: "",
    request: "",
    payloadText: "",
    evidenceText: "[]",
    proposal: null,
    audit: [],
    busy: false,
    error: "",
    empty: "",
  };
}

export function ActionConnectorsPanel({ initialEnabled }: { initialEnabled?: boolean }) {
  const [enabled, setEnabled] = useState(initialEnabled === true);
  const [state, setState] = useState<PanelState>(idleState);

  useEffect(() => {
    if (initialEnabled === false) return;
    const ctrl = new AbortController();
    fetch(STATUS_PATH, { signal: ctrl.signal })
      .then((res) => (res.ok ? res.json() : { enabled: false }))
      .then((body: { enabled?: boolean }) => {
        const on = body.enabled === true;
        setEnabled(on);
        if (on) return loadLists(ctrl.signal, setState);
      })
      .catch(() => setEnabled(false));
    return () => ctrl.abort();
  }, [initialEnabled]);

  if (!enabled) return null;
  return <ActionConnectorsPanelView state={state} setState={setState} />;
}

async function loadLists(
  signal: AbortSignal,
  setState: (update: (prev: PanelState) => PanelState) => void,
) {
  const [listRes, auditRes] = await Promise.all([
    fetch(LIST_PATH, { signal }),
    fetch(AUDIT_PATH, { signal }),
  ]);
  const listBody = listRes.ok ? ((await listRes.json()) as { connectors?: ConnectorInfo[] }) : {};
  const auditBody = auditRes.ok ? ((await auditRes.json()) as { records?: AuditRow[] }) : {};
  const connectors = Array.isArray(listBody.connectors) ? listBody.connectors : [];
  const audit = Array.isArray(auditBody.records) ? auditBody.records : [];
  setState((prev) => ({
    ...prev,
    connectors,
    connectorId: prev.connectorId || connectors[0]?.connector_id || "",
    audit,
    empty: connectors.length ? "" : "No connector manifests loaded. Set DMS_ACTION_CONNECTORS_DIR.",
  }));
}

export function ActionConnectorsPanelView({
  state,
  setState,
}: {
  state: PanelState;
  setState?: (update: (prev: PanelState) => PanelState) => void;
}) {
  const trace = state.proposal?.governed_trace?.length ? state.proposal.governed_trace : IDLE_TRACE;
  const decision = state.proposal?.decision || "";
  const canConfirm =
    Boolean(state.proposal) && decision === "auto_approved" && !state.busy;
  const canManagerConfirm =
    Boolean(state.proposal) && decision === "awaiting_manager_approval" && !state.busy;

  async function runPropose() {
    if (!setState) return;
    setState((prev) => ({ ...prev, busy: true, error: "" }));
    let payload: Record<string, unknown> | undefined;
    if (state.payloadText.trim()) {
      try {
        payload = JSON.parse(state.payloadText) as Record<string, unknown>;
      } catch {
        setState((prev) => ({ ...prev, busy: false, error: "Payload JSON is not valid." }));
        return;
      }
    }
    let evidenceRows: unknown[] = [];
    if (state.evidenceText.trim()) {
      try {
        const parsed: unknown = JSON.parse(state.evidenceText);
        if (!Array.isArray(parsed)) {
          setState((prev) => ({
            ...prev,
            busy: false,
            error: "Evidence JSON must be an array of row objects.",
          }));
          return;
        }
        evidenceRows = parsed;
      } catch {
        setState((prev) => ({ ...prev, busy: false, error: "Evidence JSON is not valid." }));
        return;
      }
    }
    try {
      const res = await fetch(PROPOSE_PATH, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          connector_id: state.connectorId,
          request: state.request,
          evidence_rows: evidenceRows,
          payload,
        }),
      });
      const body = (await res.json().catch(() => ({}))) as ProposalView & { detail?: string };
      if (!res.ok) {
        setState((prev) => ({
          ...prev,
          busy: false,
          error: typeof body.detail === "string" ? body.detail : "propose_failed",
        }));
        return;
      }
      setState((prev) => ({
        ...prev,
        busy: false,
        proposal: body,
        payloadText: JSON.stringify(body.payload ?? {}, null, 2),
      }));
    } catch {
      setState((prev) => ({ ...prev, busy: false, error: "propose_failed" }));
    }
  }

  async function runConfirm(managerApproved: boolean) {
    if (!setState || !state.proposal) return;
    setState((prev) => ({ ...prev, busy: true, error: "" }));
    let payload: Record<string, unknown> | undefined;
    if (state.payloadText.trim()) {
      try {
        payload = JSON.parse(state.payloadText) as Record<string, unknown>;
      } catch {
        setState((prev) => ({ ...prev, busy: false, error: "Payload JSON is not valid." }));
        return;
      }
    }
    try {
      const res = await fetch(
        `/api/v1/studio/action-connectors/proposals/${encodeURIComponent(state.proposal.proposal_id)}/confirm`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            confirmed: true,
            manager_approved: managerApproved,
            live_dispatch: false,
            payload,
          }),
        },
      );
      const body = (await res.json().catch(() => ({}))) as ProposalView & {
        detail?: string;
        audit_record_id?: string;
      };
      if (!res.ok) {
        setState((prev) => ({
          ...prev,
          busy: false,
          error: typeof body.detail === "string" ? body.detail : "confirm_failed",
        }));
        return;
      }
      const auditRes = await fetch(AUDIT_PATH);
      const auditBody = auditRes.ok ? ((await auditRes.json()) as { records?: AuditRow[] }) : {};
      setState((prev) => ({
        ...prev,
        busy: false,
        proposal: { ...prev.proposal, ...body } as ProposalView,
        audit: Array.isArray(auditBody.records) ? auditBody.records : prev.audit,
      }));
    } catch {
      setState((prev) => ({ ...prev, busy: false, error: "confirm_failed" }));
    }
  }

  return (
    <section className="ac-panel" data-testid="action-connectors-panel">
      <p className="ac-kicker">Studio</p>
      <h2 className="ac-title">Governed action connectors</h2>
      <p className="ac-lede">
        Draft a structured payload from a natural-language request, run the policy and spend gate,
        then confirm. Live dispatch stays off unless the operator sets the live flag.
      </p>

      {state.empty ? (
        <p className="ac-empty" data-testid="action-connectors-empty">
          {state.empty}
        </p>
      ) : null}

      <div className="ac-grid">
        <label className="ac-field">
          Connector
          <select
            data-testid="action-connectors-select"
            value={state.connectorId}
            onChange={(event) => {
              const value = event.target.value;
              setState?.((prev) => ({ ...prev, connectorId: value }));
            }}
          >
            {state.connectors.length === 0 ? <option value="">No connectors</option> : null}
            {state.connectors.map((item) => (
              <option key={item.connector_id} value={item.connector_id}>
                {item.display_name}
              </option>
            ))}
          </select>
        </label>
        <label className="ac-field">
          Action
          <textarea
            data-testid="action-connectors-request"
            value={state.request}
            placeholder="Describe the action to execute..."
            onChange={(event) => {
              const value = event.target.value;
              setState?.((prev) => ({ ...prev, request: value }));
            }}
          />
        </label>
        <label className="ac-field">
          Payload preview
          <textarea
            data-testid="action-connectors-payload"
            value={state.payloadText}
            placeholder="{}"
            onChange={(event) => {
              const value = event.target.value;
              setState?.((prev) => ({ ...prev, payloadText: value }));
            }}
          />
        </label>
        <label className="ac-field">
          Evidence rows (JSON array)
          <textarea
            data-testid="action-connectors-evidence"
            value={state.evidenceText}
            placeholder="[]"
            onChange={(event) => {
              const value = event.target.value;
              setState?.((prev) => ({ ...prev, evidenceText: value }));
            }}
          />
        </label>
      </div>

      <div className="ac-actions">
        <button
          type="button"
          className="ac-btn"
          disabled={state.busy || !state.connectorId || !state.request.trim()}
          onClick={() => void runPropose()}
        >
          {state.busy ? "Drafting…" : "Draft & check policy"}
        </button>
        <button
          type="button"
          className="ac-btn ac-btn-primary"
          data-testid="action-connectors-confirm"
          disabled={!canConfirm}
          onClick={() => void runConfirm(false)}
        >
          Approve & Execute
        </button>
        <button
          type="button"
          className="ac-btn ac-btn-warn"
          data-testid="action-connectors-manager-confirm"
          disabled={!canManagerConfirm}
          onClick={() => void runConfirm(true)}
        >
          Manager approve & execute
        </button>
      </div>
      {decision === "awaiting_manager_approval" ? (
        <p className="ac-note" data-testid="action-connectors-manager-note">
          A distinct manager or admin actor must confirm. The proposer cannot self-approve.
        </p>
      ) : null}

      {decision ? (
        <span
          className={`ac-badge${
            decision === "blocked_by_policy"
              ? " ac-badge-block"
              : decision === "awaiting_manager_approval"
                ? " ac-badge-warn"
                : ""
          }`}
          data-testid="action-connectors-decision"
        >
          {decision === "auto_approved"
            ? "Verified auto-approve"
            : decision === "awaiting_manager_approval"
              ? "Manager approval required"
              : "Blocked by policy"}
        </span>
      ) : null}

      <ol className="ac-trace" data-testid="action-connectors-trace">
        {trace.map((step) => (
          <li
            key={step.step}
            className={`ac-step is-${step.status || "idle"}`}
            data-status={step.status}
          >
            <span className="ac-dot" aria-hidden="true" />
            <div>
              <p className="ac-step-name">
                {step.step}. {step.name}
              </p>
              <p className="ac-step-detail">{step.detail}</p>
            </div>
          </li>
        ))}
      </ol>

      {state.error ? (
        <p className="ac-error" data-testid="action-connectors-error">
          {state.error}
        </p>
      ) : null}

      <div className="ac-table-wrap">
        <table className="ac-table" data-testid="action-connectors-audit">
          <thead>
            <tr>
              <th>Receipt</th>
              <th>Event</th>
              <th>Decision</th>
              <th>SHA-256</th>
            </tr>
          </thead>
          <tbody>
            {state.audit.length === 0 ? (
              <tr>
                <td colSpan={4} className="ac-step-detail">
                  No audit receipts yet. Confirm an action to log one.
                </td>
              </tr>
            ) : (
              state.audit.map((row) => (
                <tr key={row.audit_record_id}>
                  <td>{row.audit_record_id}</td>
                  <td>{row.event || "—"}</td>
                  <td>{row.decision || "—"}</td>
                  <td className="ac-digest" data-testid="action-connectors-digest">
                    {row.digest}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
