import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { connectMenuItem } from "@/components/TopBar";
import { StarterQuestions } from "@/pages/StudioPage";

const html = (demo: boolean) =>
  renderToStaticMarkup(createElement(MemoryRouter, null, createElement(StarterQuestions, { demo })));

const DEMO_TEXTS = [
  "What is our total spend by supplier country?",
  "What is total stock value by category?",
  "Which SKUs are below reorder level in warehouse A?",
  "Show warehouse capacity utilisation",
  "Which locations are cold storage?",
];

describe("Studio starter questions", () => {
  it("renders no demo question and the plain line on a non-demo space", () => {
    const out = html(false);
    for (const q of DEMO_TEXTS) expect(out).not.toContain(q);
    expect(out).toContain("Add your files above, then ask a question about them.");
  });

  it("renders the demo questions when the demo dataset is on", () => {
    const out = html(true);
    for (const q of DEMO_TEXTS) expect(out).toContain(q);
    expect(out).not.toContain("Add your files above");
  });
});

describe("TopBar connect item", () => {
  it("relabels and targets the connector panel in Operate mode", () => {
    expect(connectMenuItem("graphite")).toEqual({
      label: "Connect where your data lives (Excel, database)",
      to: "/studio#connector",
    });
  });

  it("is hidden in Ask mode, where Studio is not in the nav", () => {
    expect(connectMenuItem("cream")).toBeNull();
  });
});
