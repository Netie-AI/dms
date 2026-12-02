import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_FIGURE_DRILL } from "@/lib/proofPathFixtures";
import { FigureText } from "./FigureText";

describe("FigureText", () => {
  it("turns a figure with figure_drill into a button", () => {
    const html = renderToStaticMarkup(
      createElement(FigureText, {
        text: "Spend is RM 10.00 in MY.",
        values: [{ id: "v_spend", value: 10, label: "MY spend" }],
        drills: FAKE_FIGURE_DRILL,
        onFigure: () => undefined,
        onFallback: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="figure-drill"');
    expect(html).toContain('data-figure-ref="v_spend"');
    expect(html).toContain("RM 10.00");
    expect(html).toContain("min-h-11");
  });

  it("falls back to a plain value button when that figure has no drill", () => {
    const html = renderToStaticMarkup(
      createElement(FigureText, {
        text: "Spend is RM 10.00 in MY.",
        values: [{ id: "v_other", value: 10, label: "other" }],
        drills: FAKE_FIGURE_DRILL,
        onFigure: () => undefined,
        onFallback: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="figure-value"');
    expect(html).not.toContain('data-testid="figure-drill"');
  });
});
