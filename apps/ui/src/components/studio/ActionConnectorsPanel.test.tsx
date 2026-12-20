import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  ActionConnectorsPanel,
  ActionConnectorsPanelView,
  TRACE_STEPS,
  idleState,
  type PanelState,
  type ProposalView,
} from "./ActionConnectorsPanel";

const CONNECTORS = [
  {
    connector_id: "generic.notify.v1",
    display_name: "Generic Notify",
    description: "Sends a structured action payload to a configured endpoint.",
  },
];

const PROPOSAL: ProposalView = {
  proposal_id: "PRP-abc",
  payload: { reference_id: "REF-1", quantity: 2, unit_cost: 10 },
  decision: "auto_approved",
  policy_decision_reason: "Amount is within the auto-approve limit.",
  governed_trace: TRACE_STEPS.map((name, index) => ({
    step: String(index + 1),
    name,
    status: index < 2 ? "passed" : "pending",
    detail: index === 3 ? "AUD-DEADBEEF" : "ok",
  })),
  digest: "a".repeat(64),
  audit_record_id: "AUD-DEADBEEF",
  amount: 20,
  reference_id: "REF-1",
};

function view(state: PanelState): string {
  return renderToStaticMarkup(createElement(ActionConnectorsPanelView, { state }));
}

describe("ActionConnectorsPanel", () => {
  it("is hidden when disabled", () => {
    const html = renderToStaticMarkup(
      createElement(ActionConnectorsPanel, { initialEnabled: false }),
    );
    expect(html).toBe("");
  });

  it("renders the connector list, 4-step governed trace, confirm flow, and audit receipt", () => {
    const state: PanelState = {
      ...idleState(),
      connectors: CONNECTORS,
      connectorId: "generic.notify.v1",
      request: "Notify the on-call channel for this row.",
      payloadText: JSON.stringify(PROPOSAL.payload, null, 2),
      evidenceText: '[{"id":1}]',
      proposal: PROPOSAL,
      audit: [
        {
          audit_record_id: "AUD-DEADBEEF",
          digest: "a".repeat(64),
          event: "confirmed",
          decision: "auto_approved",
          reference_id: "REF-1",
        },
      ],
    };
    const html = view(state);
    expect(html).toContain('data-testid="action-connectors-panel"');
    expect(html).toContain("Generic Notify");
    expect(html).toContain("Describe the action to execute...");
    expect(html).toContain('data-testid="action-connectors-trace"');
    expect(html).toContain("1. DMS Evidence Check");
    expect(html).toContain("2. Policy &amp; Spend Gate");
    expect(html).toContain("3. Human Confirmation / Secret Signing");
    expect(html).toContain("4. Audit Receipt Logged");
    expect(html).toContain('data-testid="action-connectors-confirm"');
    expect(html).toContain("Approve &amp; Execute");
    expect(html).toContain('data-testid="action-connectors-evidence"');
    expect(html).toContain('data-testid="action-connectors-audit"');
    expect(html).toContain("AUD-DEADBEEF");
    expect(html).toContain("a".repeat(64));
    expect(html).toContain("Verified auto-approve");
    expect(html).toContain('data-testid="action-connectors-confirm"');
  });

  it("keeps manager approval on a distinct button and does not self-approve", () => {
    const state: PanelState = {
      ...idleState(),
      connectors: CONNECTORS,
      connectorId: "generic.notify.v1",
      request: "Notify the on-call channel for this row.",
      payloadText: JSON.stringify(PROPOSAL.payload, null, 2),
      proposal: {
        ...PROPOSAL,
        decision: "awaiting_manager_approval",
        policy_decision_reason: "Amount is above the manager-approval threshold.",
      },
    };
    const html = view(state);
    expect(html).toContain("Manager approval required");
    expect(html).toContain("Manager approve &amp; execute");
    expect(html).toContain('data-testid="action-connectors-manager-confirm"');
    expect(html).toContain("A distinct manager or admin actor must confirm");
    expect(html).toMatch(
      /data-testid="action-connectors-confirm"[^>]*disabled/,
    );
  });
});
