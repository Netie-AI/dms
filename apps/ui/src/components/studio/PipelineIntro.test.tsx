import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { PipelineIntro } from "./PipelineIntro";

const html = (stage?: number) =>
  renderToStaticMarkup(createElement(PipelineIntro, { open: true, stage, onDismiss: () => undefined, onStartTour: () => undefined }));

describe("PipelineIntro", () => {
  it("renders the three live stages and the tour controls", () => {
    const out = html(0);
    expect(out).toContain('data-testid="pipeline-intro"');
    expect(out).toContain("What is happening");
    expect(out).toContain("Connect");
    expect(out).toContain("Ask and verify");
    expect(out).toContain("Reports and slides");
    expect(out).toContain('data-testid="pipeline-intro-step-connect"');
    expect(out).toContain('data-testid="pipeline-intro-step-ask"');
    expect(out).toContain('data-testid="pipeline-intro-step-create"');
    expect(out).toContain('data-testid="pipeline-intro-tour"');
    expect(out).toContain("Take the tour");
    expect(out).toContain('data-testid="pipeline-intro-dismiss"');
    expect(out).toContain('data-testid="pipeline-intro-skip"');
  });

  it("shows the live query and verified rows on the ask stage", () => {
    const out = html(1);
    expect(out).toContain('data-stage="ask"');
    expect(out).toContain('data-testid="pipeline-intro-sql"');
    expect(out).toContain("SELECT category, SUM(value) FROM granted_tables");
    expect(out).toContain('data-testid="pipeline-intro-verified"');
    expect(out).toContain("Verified");
  });

  it("shows the chart and slide preview on the create stage", () => {
    const out = html(2);
    expect(out).toContain('data-stage="create"');
    expect(out).toContain('data-testid="pipeline-intro-chart"');
    expect(out).toContain('data-testid="pipeline-intro-slides"');
    expect(out).toContain("Board pack");
  });

  it("renders nothing when closed", () => {
    const out = renderToStaticMarkup(createElement(PipelineIntro, { open: false }));
    expect(out).toBe("");
  });
});
