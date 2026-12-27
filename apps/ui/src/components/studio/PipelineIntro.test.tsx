import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { PipelineIntro } from "./PipelineIntro";

const html = (stage?: number, extra?: { spaceName?: string | null; sourceCount?: number | null }) =>
  renderToStaticMarkup(
    createElement(PipelineIntro, {
      open: true,
      stage,
      onDismiss: () => undefined,
      onStartTour: () => undefined,
      ...extra,
    }),
  );

describe("PipelineIntro", () => {
  it("renders a walkthrough preview of the four workflow stages", () => {
    const out = html(0);
    expect(out).toContain('data-testid="pipeline-intro"');
    expect(out).toContain("Interactive walkthrough preview");
    expect(out).toContain("How Studio works");
    expect(out).toContain("not a live query");
    expect(out).toContain("Connect source");
    expect(out).toContain("Inspect schema");
    expect(out).toContain("Ask with verified SQL");
    expect(out).toContain("Export deck or app");
    expect(out).toContain('data-testid="pipeline-intro-step-connect"');
    expect(out).toContain('data-testid="pipeline-intro-step-schema"');
    expect(out).toContain('data-testid="pipeline-intro-step-ask"');
    expect(out).toContain('data-testid="pipeline-intro-step-create"');
    expect(out).toContain('data-testid="pipeline-intro-tour"');
    expect(out).not.toContain("Packing");
    expect(out).not.toContain("Board pack");
    expect(out).not.toContain("granted_tables");
  });

  it("shows the ask stage as a process, not fabricated SQL or a Verified badge", () => {
    const out = html(2);
    expect(out).toContain('data-stage="ask"');
    expect(out).toContain('data-testid="pipeline-intro-ask"');
    expect(out).toContain("Question");
    expect(out).toContain("Figure check");
    expect(out).not.toContain("SELECT");
    expect(out).not.toContain("Verified");
    expect(out).not.toContain("Packing");
    expect(out).not.toContain(">42<");
  });

  it("shows the export stage as deck/app silhouettes, not a fake pack", () => {
    const out = html(3);
    expect(out).toContain('data-stage="create"');
    expect(out).toContain('data-testid="pipeline-intro-chart"');
    expect(out).toContain('data-testid="pipeline-intro-slides"');
    expect(out).toContain("Deck");
    expect(out).not.toContain("Board pack");
  });

  it("prints live Space metadata when given, never invented rows", () => {
    const live = html(0, { spaceName: "Warehouse Ops", sourceCount: 4 });
    expect(live).toContain('data-testid="pipeline-intro-space"');
    expect(live).toContain("Asking: Warehouse Ops · 4 sources");
    const empty = html(0);
    expect(empty).toContain("Asking: Company-wide");
  });

  it("renders nothing when closed", () => {
    const out = renderToStaticMarkup(createElement(PipelineIntro, { open: false }));
    expect(out).toBe("");
  });
});
