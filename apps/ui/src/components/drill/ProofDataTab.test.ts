import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_FIGURE_DRILL } from "@/lib/proofPathFixtures";
import { ProofDataTab } from "./ProofDataTab";

describe("ProofDataTab", () => {
  it("makes a figure with figure_drill a button", () => {
    const html = renderToStaticMarkup(
      createElement(ProofDataTab, {
        values: [{ id: "v_spend", value: 10, label: "MY spend" }],
        drills: FAKE_FIGURE_DRILL,
        onFigure: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="proof-data-tab"');
    expect(html).toContain('data-testid="figure-drill"');
    expect(html).toContain('data-figure-ref="v_spend"');
    expect(html).toContain("MY spend");
  });

  it("leaves a figure without a drill as text", () => {
    const html = renderToStaticMarkup(
      createElement(ProofDataTab, {
        values: [{ id: "v_other", value: 3, label: "other" }],
        drills: FAKE_FIGURE_DRILL,
        onFigure: () => undefined,
      }),
    );
    expect(html).toContain("other");
    expect(html).toContain('data-figure-ref="v_spend"');
  });
});
