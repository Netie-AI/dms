import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  STEWARD_EMPTY,
  STEWARD_NO_SPACE,
  StewardApproval,
  StewardApprovalView,
} from "./StewardApproval";
import type { OntologyDraftItem, ReadyJoinCandidate } from "@/lib/ontologyApi";

const link: OntologyDraftItem = {
  id: "link-1",
  version_id: "ver-1",
  kind: "link",
  payload: {
    name: "orders_customer_fk",
    from_object: "orders",
    from_columns: ["customer_id"],
    to_object: "customers",
    to_columns: ["id"],
    status: "unverified",
    evidence: { child_distinct: 12, matched_parent_keys: 10, coverage: 0.83, max_fanout: 3 },
  },
  status: "proposed",
  source: "compile",
  provenance: {},
  created_by: "fde",
  approved_by: null,
  approval_ref: null,
  ts: "2026-12-02T09:00:00Z",
};

const approved: OntologyDraftItem = {
  ...link,
  id: "link-2",
  status: "approved",
  approved_by: "ada",
  ts: "2026-12-02T10:00:00Z",
  payload: { ...link.payload, status: "verified", evidence: { child_distinct: 12, matched_parent_keys: 12, coverage: 1, max_fanout: 1 } },
};

const join: ReadyJoinCandidate = {
  id: "join-1",
  from_table: "orders",
  from_column: "customer_id",
  to_table: "customers",
  to_column: "id",
  origin: "name",
  status: "proposed",
  needs_confirm: true,
  value_support: false,
};

const noop = () => undefined;

function view(over: Partial<Parameters<typeof StewardApprovalView>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(StewardApprovalView, {
      spaceId: "space-1",
      items: [],
      joins: [],
      versionId: "ver-1",
      loading: false,
      error: null,
      busyId: null,
      notice: null,
      onApprove: noop,
      onRevoke: noop,
      onApproveVersion: noop,
      onConfirmJoin: noop,
      ...over,
    }),
  );
}

describe("StewardApproval", () => {
  it("renders nothing when guided setup is off", () => {
    const html = renderToStaticMarkup(
      createElement(StewardApproval, { spaceId: "space-1", enabled: false }),
    );
    expect(html).toBe("");
  });

  it("empty draft says what to do first", () => {
    const html = view();
    expect(html).toContain(STEWARD_EMPTY);
    expect(html).toContain('data-testid="steward-empty"');
    expect(html).not.toContain("Internal Server Error");
  });

  it("missing Space says to pick one", () => {
    const html = view({ spaceId: null, items: [], joins: [] });
    expect(html).toContain(STEWARD_NO_SPACE);
  });

  it("an error is a next action, not the server body", () => {
    const html = view({ error: "This screen is for a steward. Sign in as the steward, then try again." });
    expect(html).toContain("Sign in as the steward");
    expect(html).not.toContain("steward_grant_required");
    expect(html).not.toContain("Traceback");
  });

  it("lists a proposed link with evidence, the decision it needs, and who proposed it", () => {
    const html = view({ items: [link], versionId: "ver-1" });
    expect(html).toContain("orders_customer_fk");
    expect(html).toContain("child_distinct 12");
    expect(html).toContain("matched keys 10");
    expect(html).toContain("coverage 0.83");
    expect(html).toContain("max_fanout 3");
    expect(html).toContain("Dirty key");
    expect(html).toContain("Many-to-one");
    expect(html).toContain("Proposed by fde at 2026-12-02T09:00:00Z");
    expect(html).toContain('data-testid="steward-approve-link-1"');
    expect(html).toContain('data-testid="steward-revoke-link-1"');
    expect(html).toContain('data-testid="steward-approve-version"');
  });

  it("an approved item shows who and when, with no approve button", () => {
    const html = view({ items: [approved] });
    expect(html).toContain("Approved by ada at 2026-12-02T10:00:00Z");
    expect(html).not.toContain('data-testid="steward-approve-link-2"');
  });

  it("a ready join that still needs confirm is not auto-approved", () => {
    const html = view({ joins: [join] });
    expect(html).toContain("Confirm this join only if the steward agrees");
    expect(html).toContain("Nothing is auto-approved");
    expect(html).toContain('data-testid="steward-confirm-join-join-1"');
    expect(html).toContain("Inferred from a shared column name");
  });
});
