import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_FIGURE_DRILL, fakeDrillPage } from "@/lib/proofPathFixtures";
import { FigureRowsView } from "./FigureRowsView";

describe("FigureRowsView", () => {
  it("shows page 1, the total, label columns, and a copy-link control", () => {
    const html = renderToStaticMarkup(
      createElement(FigureRowsView, {
        entry: FAKE_FIGURE_DRILL[0],
        pageData: fakeDrillPage(0),
        onClose: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="figure-rows"');
    expect(html).toContain('data-testid="figure-rows-total"');
    expect(html).toContain("40 rows");
    expect(html).toContain("Page 1 of 2");
    expect(html).toContain("Site 1");
    expect(html).not.toContain(">L1<");
    expect(html).toContain('data-testid="figure-rows-copy-link"');
    expect(html).toContain("Copy link");
    expect(html).toContain("min-h-11");
    expect(html).toContain("Next");
  });

  it("shows page 2 when that page is loaded", () => {
    const html = renderToStaticMarkup(
      createElement(FigureRowsView, {
        entry: FAKE_FIGURE_DRILL[0],
        pageData: fakeDrillPage(25),
        onClose: () => undefined,
      }),
    );
    expect(html).toContain("Page 2 of 2");
    expect(html).toContain("Site 26");
    expect(html).toContain("40 rows");
  });

  it("does not invent a total or page-of-N when the API omitted total", () => {
    const html = renderToStaticMarkup(
      createElement(FigureRowsView, {
        entry: FAKE_FIGURE_DRILL[0],
        pageData: { rows: [{ name: "Site 1" }], offset: 0, limit: 25 },
        onClose: () => undefined,
      }),
    );
    expect(html).toContain("Site 1");
    expect(html).not.toContain("1 rows");
    expect(html).not.toContain("Page 1 of 1");
    expect(html).not.toContain(" of 1");
  });
});
