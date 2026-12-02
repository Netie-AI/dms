import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { OntologyConfirmList } from "./OntologyConfirm";
import type { CustomerOntology } from "@/lib/api";

const items: CustomerOntology = {
  space_id: "space-1",
  proposed: [
    {
      id: "item-1",
      version_id: "ver-1",
      kind: "object",
      status: "proposed",
      payload: { name: "Customer", description: "A buyer" },
      ts: "2026-12-02T00:00:00+00:00",
    },
  ],
  confirmed: [
    {
      id: "item-2",
      version_id: "ver-2",
      kind: "measure",
      status: "approved",
      payload: { name: "order_count", description: "How many" },
      ts: "2026-12-02T01:00:00+00:00",
      confirmed_by: "ada",
      confirmed_at: "2026-12-02T01:00:00+00:00",
      confirm_version: 1,
    },
  ],
};

describe("OntologyConfirmList", () => {
  it("shows who confirmed, when, and the version", () => {
    const html = renderToStaticMarkup(createElement(OntologyConfirmList, { items }));
    expect(html).toContain('data-testid="ontology-confirm"');
    expect(html).toContain("object Customer");
    expect(html).toContain('data-testid="ontology-confirmed"');
    expect(html).toContain("Confirmed by ada at 2026-12-02T01:00:00+00:00");
    expect(html).toContain("Version ver-2, confirm 1");
  });
});
