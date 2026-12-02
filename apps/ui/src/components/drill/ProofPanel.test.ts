import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_FIGURE_DRILL } from "@/lib/proofPathFixtures";
import { ProofPanel, proofInspectorJson } from "./ProofPanel";

describe("ProofPanel", () => {
  it("opens on the Data tab with figure buttons", () => {
    const html = renderToStaticMarkup(
      createElement(ProofPanel, {
        envelope: {
          values: [{ id: "v_spend", value: 10, label: "MY spend" }],
          figure_drill: FAKE_FIGURE_DRILL,
          sql_used: "SELECT 1",
          rows: [{ a: 1 }],
          contributing_sources: [{ ref_id: "s1" }],
        },
        onFigure: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="proof-panel"');
    expect(html).toContain('data-testid="proof-tab-data"');
    expect(html).toContain('data-testid="proof-data-tab"');
    expect(html).toContain('data-testid="figure-drill"');
  });

  it("inspector JSON omits drillthrough and permalink tokens", () => {
    const body = JSON.stringify(proofInspectorJson(FAKE_FIGURE_DRILL, 2, 1));
    expect(body).toContain("v_spend");
    expect(body).not.toContain("token");
    expect(body).not.toContain("dt_fig_spend");
    expect(body).not.toContain("permalink");
  });
});
