import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CreatePreview, chartFor, type CreateArtifact } from "./CreatePreview";

const ROWS = [
  { month: "Jan", amount: 15 },
  { month: "Feb", amount: 18 },
  { month: "Mar", amount: 21 },
];

const APP: CreateArtifact = {
  kind: "app",
  title: "Orders",
  parts: [
    {
      id: "by_month",
      title: "Orders by month",
      body: "The chart follows the granted table.",
      rows: ROWS,
      charts: [{ label: "Orders", type: "bar", x: "month", series: ["amount"], rows: ROWS }],
    },
  ],
};

const DOC: CreateArtifact = {
  kind: "doc",
  title: "Q1 brief",
  parts: [
    {
      id: "cover",
      title: "What moved",
      body: "Orders rose through the first quarter.",
      rows: ROWS,
    },
  ],
};

const SLIDES: CreateArtifact = {
  kind: "slides",
  title: "Orders deck",
  parts: [
    {
      id: "s1",
      title: "Trend",
      body: "Orders moved from 15 to 21.",
      rows: ROWS,
      charts: [{ label: "Monthly orders", type: "line", x: "month", series: ["amount"], rows: ROWS }],
    },
    {
      id: "s2",
      title: "Takeaway",
      body: "The granted table is enough for this reading.",
    },
  ],
};

describe("CreatePreview", () => {
  it("renders a designed app, not a title dump", () => {
    const markup = renderToStaticMarkup(createElement(CreatePreview, { kind: "app", artifact: APP }));
    expect(markup).toContain('data-kind="app"');
    expect(markup).toContain("Orders by month");
    expect(markup).toContain("The chart follows the granted table.");
    expect(markup).toContain("<rect");
    expect(markup).not.toContain("create-quiet");
    expect(markup).toContain(">21<");
  });

  it("renders a brief with body copy and a chart", () => {
    const markup = renderToStaticMarkup(createElement(CreatePreview, { kind: "doc", artifact: DOC }));
    expect(markup).toContain('data-kind="doc"');
    expect(markup).toContain("Q1 brief");
    expect(markup).toContain("Orders rose through the first quarter.");
    expect(markup).toContain("<rect");
  });

  it("renders slides as 16:9 pages with a chart", () => {
    const markup = renderToStaticMarkup(
      createElement(CreatePreview, { kind: "slides", artifact: SLIDES }),
    );
    expect(markup).toContain('data-kind="slides"');
    expect(markup).toContain("1 / 2");
    expect(markup).toContain("Trend");
    expect(markup).toContain("<polyline");
    expect(chartFor(SLIDES.parts![0], SLIDES.parts![0].charts![0])?.chart.kind).toBe("line");
  });
});
