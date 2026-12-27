import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { StudioTour } from "./StudioTour";

describe("StudioTour", () => {
  it("renders nothing when closed so the app is not blocked", () => {
    const out = renderToStaticMarkup(createElement(StudioTour, { open: false }));
    expect(out).toBe("");
  });

  it("shows Next, Back, Skip and the first step when open", () => {
    const out = renderToStaticMarkup(
      createElement(StudioTour, { open: true, step: 0, onClose: () => undefined }),
    );
    expect(out).toContain('data-testid="studio-tour"');
    expect(out).toContain('data-step="space"');
    expect(out).toContain('data-testid="studio-tour-card"');
    expect(out).toContain('role="dialog"');
    expect(out).toContain("Pick the Space");
    expect(out).toContain("Step 1 of 5");
    expect(out).toContain('data-testid="studio-tour-next"');
    expect(out).toContain(">Next<");
    expect(out).toContain('data-testid="studio-tour-back"');
    expect(out).toContain('data-testid="studio-tour-skip"');
    expect(out).toContain("Skip");
  });

  it("labels the last step Done", () => {
    const out = renderToStaticMarkup(
      createElement(StudioTour, { open: true, step: 4, onClose: () => undefined }),
    );
    expect(out).toContain('data-step="create"');
    expect(out).toContain("Reports and slides");
    expect(out).toContain("Step 5 of 5");
    expect(out).toContain(">Done<");
  });
});
