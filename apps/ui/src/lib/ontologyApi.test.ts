import { afterEach, describe, expect, it, vi } from "vitest";
import {
  approveOntologyItem,
  auditLine,
  evidenceFromPayload,
  joinDecisionNeeded,
  joinOriginCopy,
  ontologyDiffPath,
  stewardRefusal,
  type OntologyDraftItem,
} from "./ontologyApi";

afterEach(() => vi.unstubAllGlobals());

function item(over: Partial<OntologyDraftItem> = {}, payload: Record<string, unknown> = {}): OntologyDraftItem {
  return {
    id: "link-1",
    version_id: "ver-1",
    kind: "link",
    payload,
    status: "proposed",
    source: "compile",
    provenance: {},
    created_by: "fde",
    approved_by: null,
    approval_ref: null,
    ts: "2026-12-02T10:00:00Z",
    ...over,
  };
}

describe("stewardRefusal", () => {
  it("maps steward and missing-item codes to a next action, never a raw body", () => {
    expect(stewardRefusal(403, { detail: "steward_grant_required" })).toContain("Sign in as the steward");
    expect(stewardRefusal(404, { detail: "onto_confirm_off" })).toContain("Approve each item");
    expect(stewardRefusal(404, { detail: "ready_joins_disabled" })).toContain("enable guided joins");
    expect(stewardRefusal(404, { detail: "ontology_item_not_found" })).toContain("Refresh the list");
    expect(stewardRefusal(500, { detail: '{"stack":"boom"}' })).not.toContain("boom");
    expect(stewardRefusal(500, { detail: '{"stack":"boom"}' })).toContain("Refresh");
  });
});

describe("evidence and join decision", () => {
  it("reads nested evidence fields as the API returns them", () => {
    const evidence = evidenceFromPayload({
      evidence: { child_distinct: 12, matched_parent_keys: 10, coverage: 0.83, max_fanout: 4 },
    });
    expect(evidence).toEqual({
      child_distinct: 12,
      matched_parent_keys: 10,
      coverage: 0.83,
      max_fanout: 4,
    });
  });

  it("names the decision a dirty key, many-to-one, or bridge still needs", () => {
    const dirty = joinDecisionNeeded(
      item({}, { status: "unverified", evidence: { coverage: 0.4, child_distinct: 10, matched_parent_keys: 4 } }),
    );
    expect(dirty).toContain("Dirty key");
    expect(dirty).toContain("0.4");
    const fanout = joinDecisionNeeded(item({}, { evidence: { max_fanout: 6 } }));
    expect(fanout).toContain("Many-to-one");
    expect(fanout).toContain("6");
    const bridge = joinDecisionNeeded(item({}, { bridge: true }));
    expect(bridge).toContain("Bridge");
    const unverified = joinDecisionNeeded(item({}, { status: "unverified" }));
    expect(unverified).toContain("Nothing is approved until you do");
    expect(joinDecisionNeeded(item({ kind: "object" }, {}))).toBeNull();
  });

  it("copies ready-join origin without inventing a verdict", () => {
    expect(joinOriginCopy("name")).toContain("shared column name");
    expect(joinOriginCopy("values")).toContain("matching values");
  });

  it("prints who and when", () => {
    expect(auditLine("Approved", "ada", "2026-12-02T10:00:00Z")).toBe(
      "Approved by ada at 2026-12-02T10:00:00Z",
    );
  });

  it("diff path names the Space", () => {
    expect(ontologyDiffPath("space-1")).toBe("/v1/ontology/data/diff?space_id=space-1");
    expect(ontologyDiffPath(null)).toBe("/v1/ontology/data/diff");
  });
});

describe("approveOntologyItem", () => {
  it("posts the existing approve route and returns the item", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo) => {
        expect(String(input)).toContain("/api/v1/ontology/data/items/link-1/approve");
        return new Response(
          JSON.stringify(item({ status: "approved", approved_by: "ada", ts: "2026-12-02T11:00:00Z" })),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );
    const next = await approveOntologyItem("link-1");
    expect(next.status).toBe("approved");
    expect(next.approved_by).toBe("ada");
  });

  it("a 403 becomes the steward sentence, not the server body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "steward_grant_required" }), { status: 403 })),
    );
    await expect(approveOntologyItem("link-1")).rejects.toThrow(/Sign in as the steward/);
  });
});
