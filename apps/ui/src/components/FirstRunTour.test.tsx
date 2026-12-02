import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FirstRunTourView, ReplayTourButton } from "./FirstRunTour";
import { tourSteps } from "@/lib/firstRunTour";
import { SUGGESTED_QUESTIONS } from "@/lib/fixtures";

const steps = tourSteps({ mode: "cream", readyGuide: false, includeCreate: true });

describe("FirstRunTourView", () => {
  it("shows the ask step with a starter question and Skip", () => {
    const html = renderToStaticMarkup(
      createElement(FirstRunTourView, {
        steps,
        stepIndex: 0,
        example: SUGGESTED_QUESTIONS[0],
        onSkip: () => undefined,
        onNext: () => undefined,
        onBack: () => undefined,
        onFill: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="first-run-tour"');
    expect(html).toContain('data-tour-step="ask"');
    expect(html).toContain("Step 1 of 4");
    expect(html).toContain("Ask a question");
    expect(html).toContain("Nothing is sent until you press Ask");
    expect(html).toContain(SUGGESTED_QUESTIONS[0]);
    expect(html).toContain('data-testid="tour-skip"');
    expect(html).toContain("max-lg:min-h-11");
    expect(html).not.toContain("/studio");
    expect(html).not.toContain("categoty");
  });

  it("names Library, Trust, and Create without hiding the composer", () => {
    const data = renderToStaticMarkup(
      createElement(FirstRunTourView, {
        steps,
        stepIndex: 1,
        example: null,
        onSkip: () => undefined,
        onNext: () => undefined,
        onBack: () => undefined,
        onFill: () => undefined,
      }),
    );
    expect(data).toContain("See where the data lives");
    expect(data).toContain("Library and Spaces");
    expect(data).toContain('data-testid="tour-back"');
    expect(data).toContain("max-lg:min-h-11");

    const trust = renderToStaticMarkup(
      createElement(FirstRunTourView, {
        steps,
        stepIndex: 2,
        example: null,
        onSkip: () => undefined,
        onNext: () => undefined,
        onBack: () => undefined,
        onFill: () => undefined,
      }),
    );
    expect(trust).toContain("Trust the badge");

    const create = renderToStaticMarkup(
      createElement(FirstRunTourView, {
        steps,
        stepIndex: 3,
        example: null,
        onSkip: () => undefined,
        onNext: () => undefined,
        onBack: () => undefined,
        onFill: () => undefined,
      }),
    );
    expect(create).toContain("Start a doc, deck, or app");
    expect(create).toContain("This tour will not run one");
    expect(create).toContain("Done");
  });
});

describe("ReplayTourButton", () => {
  it("is a discreet control", () => {
    const html = renderToStaticMarkup(createElement(ReplayTourButton));
    expect(html).toContain('data-testid="replay-tour"');
    expect(html).toContain("Replay tour");
    expect(html).toContain("max-lg:min-h-11");
  });
});
