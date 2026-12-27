import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { applyTourKey } from "@/lib/studioGuide";
import { StudioTour } from "./StudioTour";
import { TryAskQuestions } from "./TryAskQuestions";

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, "StudioTour.tsx"), "utf8");

const html = (step = 0) =>
  renderToStaticMarkup(createElement(StudioTour, { open: true, step, onClose: () => undefined }));

describe("StudioTour", () => {
  it("renders nothing when closed so the app is not blocked", () => {
    const out = renderToStaticMarkup(createElement(StudioTour, { open: false }));
    expect(out).toBe("");
  });

  it("shows Next and Skip on step 1, and does not render a disabled Back", () => {
    const out = html(0);
    expect(out).toContain('data-testid="studio-tour"');
    expect(out).toContain('data-step="space"');
    expect(out).toContain('role="dialog"');
    expect(out).toContain("Pick the Space");
    expect(out).toContain("Step 1 of 5");
    expect(out).toContain('data-testid="studio-tour-next"');
    expect(out).toContain(">Next<");
    expect(out).toContain('data-testid="studio-tour-skip"');
    expect(out).not.toContain('data-testid="studio-tour-back"');
    expect(out).not.toContain("disabled");
    const firstButton = out.split('data-testid="studio-tour-card"')[1]?.match(/<button\b[^>]*>/)?.[0];
    expect(firstButton).toContain('data-testid="studio-tour-next"');
  });

  it("renders Back once it is an enabled control", () => {
    const out = html(1);
    expect(out).toContain('data-testid="studio-tour-back"');
    expect(out).not.toContain("disabled");
  });

  it("labels the last step Done", () => {
    const out = html(4);
    expect(out).toContain('data-step="create"');
    expect(out).toContain("Reports and slides");
    expect(out).toContain("Step 5 of 5");
    expect(out).toContain(">Done<");
  });

  it("falls back when no tour anchor is in the document", () => {
    expect(html(0)).toContain('data-fallback="hidden"');
    expect(html(0)).toContain("is-fallback");
  });

  it("maps Escape and arrows without scrolling from measure", () => {
    expect(applyTourKey("ArrowRight", 0)).toEqual({ index: 1, done: false });
    expect(applyTourKey("ArrowLeft", 1)).toEqual({ index: 0, done: false });
    expect(applyTourKey("ArrowLeft", 0)).toEqual({ index: 0, done: false });
    expect(applyTourKey("Escape", 2)).toEqual({ index: 2, done: true });
    expect(applyTourKey("ArrowRight", 4)).toEqual({ index: 4, done: true });
    expect(applyTourKey("Tab", 0)).toEqual({ index: 0, done: false });
    const measure = src.slice(
      src.indexOf("const measure = useCallback"),
      src.indexOf("useLayoutEffect(() => {"),
    );
    expect(measure).toContain("getBoundingClientRect");
    expect(measure).not.toMatch(/scrollIntoView/);
    expect(src).toMatch(/scrollIntoView\(\{\s*block: "nearest"/);
    expect(src).toMatch(/applyTourKey\(e\.key, index\)/);
  });
});

describe("TryAskQuestions", () => {
  it("renders three tap buttons from loaded names, and nothing when empty", () => {
    const html = renderToStaticMarkup(
      createElement(TryAskQuestions, {
        questions: [
          "How many rows are in orders?",
          "What is the total of amount in orders?",
          "Show orders by region",
        ],
        onAsk: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="try-ask"');
    expect(html).toContain("How many rows are in orders?");
    expect(html).toContain("What is the total of amount in orders?");
    expect(html).toContain("Show orders by region");
    expect(html.match(/data-testid="try-ask-chip"/g)?.length).toBe(3);
    expect(html).not.toMatch(/SKU|warehouse|supplier country/i);
    const empty = renderToStaticMarkup(
      createElement(TryAskQuestions, { questions: [], onAsk: () => undefined }),
    );
    expect(empty).toBe("");
  });
});
