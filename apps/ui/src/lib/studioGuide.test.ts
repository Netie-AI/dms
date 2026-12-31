import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { SUGGESTED_QUESTIONS, starterQuestions } from "./fixtures";
import { questionsFromSchema } from "./schemaQuestions";
import {
  ASK_KEY,
  INTRO_KEY,
  PIPELINE_STAGES,
  TOUR_STEPS,
  applyTourKey,
  emitGuide,
  nextTourIndex,
  onGuide,
  pickTourAnchor,
  popoverPlacement,
  prefersReducedMotion,
  prevTourIndex,
  readGuideFlag,
  spotlightRect,
  tourKeyAction,
  wrapPipelineStage,
  writeGuideFlag,
} from "./studioGuide";

const here = dirname(fileURLToPath(import.meta.url));

class MemoryStore {
  map = new Map<string, string>();
  getItem(key: string) {
    return this.map.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.map.set(key, value);
  }
  removeItem(key: string) {
    this.map.delete(key);
  }
}

describe("studio guide flags", () => {
  it("reads and writes localStorage-shaped flags", () => {
    const store = new MemoryStore();
    expect(readGuideFlag(INTRO_KEY, store)).toBe(false);
    writeGuideFlag(INTRO_KEY, true, store);
    expect(store.getItem(INTRO_KEY)).toBe("1");
    expect(readGuideFlag(INTRO_KEY, store)).toBe(true);
    writeGuideFlag(INTRO_KEY, false, store);
    expect(readGuideFlag(INTRO_KEY, store)).toBe(false);
    writeGuideFlag(ASK_KEY, true, store);
    expect(readGuideFlag(ASK_KEY, store)).toBe(true);
  });

  it("treats a missing store as not dismissed", () => {
    expect(readGuideFlag(INTRO_KEY, null)).toBe(false);
  });
});

describe("studio guide motion and keys", () => {
  it("honours prefers-reduced-motion", () => {
    expect(prefersReducedMotion({ matches: true })).toBe(true);
    expect(prefersReducedMotion({ matches: false })).toBe(false);
    expect(prefersReducedMotion(null)).toBe(false);
  });

  it("maps Escape, arrows, and Enter", () => {
    expect(tourKeyAction("Escape")).toBe("skip");
    expect(tourKeyAction("ArrowRight")).toBe("next");
    expect(tourKeyAction("ArrowLeft")).toBe("back");
    expect(tourKeyAction("Enter")).toBeNull();
    expect(tourKeyAction("Tab")).toBeNull();
  });
});

describe("studio guide indexes", () => {
  it("clamps next and back, wraps the intro loop", () => {
    expect(nextTourIndex(0, 5)).toBe(1);
    expect(nextTourIndex(4, 5)).toBe(4);
    expect(prevTourIndex(0)).toBe(0);
    expect(prevTourIndex(2)).toBe(1);
    expect(wrapPipelineStage(4, 4)).toBe(0);
    expect(wrapPipelineStage(-1, 4)).toBe(3);
    expect(applyTourKey("ArrowRight", 0)).toEqual({ index: 1, done: false });
    expect(applyTourKey("Escape", 0)).toEqual({ index: 0, done: true });
  });

  it("walks connect, schema, ask, then export", () => {
    expect(PIPELINE_STAGES.map((s) => s.id)).toEqual(["connect", "schema", "ask", "create"]);
    expect(TOUR_STEPS.map((s) => s.id)).toEqual(["space", "connect", "ask", "sql", "create"]);
  });
});

describe("studio tour placement", () => {
  it("places the popover below when it fits, else above, and clamps to the viewport", () => {
    const below = popoverPlacement(
      { top: 40, left: 100, width: 80, height: 24, bottom: 64 },
      { width: 280, height: 120 },
      { width: 800, height: 600 },
    );
    expect(below.side).toBe("below");
    expect(below.top).toBe(76);
    expect(below.left).toBeGreaterThanOrEqual(12);

    const above = popoverPlacement(
      { top: 500, left: 20, width: 80, height: 40, bottom: 540 },
      { width: 280, height: 140 },
      { width: 400, height: 580 },
    );
    expect(above.side).toBe("above");
    expect(above.top).toBeGreaterThanOrEqual(12);
    expect(above.left + 280).toBeLessThanOrEqual(400 - 12);
  });

  it("pads the spotlight around the target", () => {
    const box = spotlightRect({
      top: 10,
      left: 20,
      width: 100,
      height: 30,
      bottom: 40,
      right: 120,
      x: 20,
      y: 10,
      toJSON() {
        return this;
      },
    } as DOMRect);
    expect(box).toEqual({ top: 2, left: 12, width: 116, height: 46, bottom: 48 });
  });
});

describe("pickTourAnchor", () => {
  it("returns null when the root has no match", () => {
    expect(pickTourAnchor(TOUR_STEPS[0], null)).toBeNull();
  });
});

describe("schema questions after the tour", () => {
  it("derives three questions from loaded tables, not a domain pack", () => {
    const chips = questionsFromSchema(
      [
        {
          name: "kelopak_invoices",
          attributes: [
            { name: "amount", type: "decimal" },
            { name: "region", type: "varchar" },
          ],
        },
      ],
      3,
    );
    expect(chips).toEqual([
      "How many rows are in kelopak invoices?",
      "What is the total of amount in kelopak invoices?",
      "Show kelopak invoices by region",
    ]);
    expect(questionsFromSchema([])).toEqual([]);
    expect(
      questionsFromSchema([
        {
          name: "facts",
          attributes: [
            { name: "year", type: "integer" },
            { name: "fx_rate", type: "decimal" },
            { name: "sku_code", type: "integer" },
            { name: "amount", type: "decimal" },
          ],
        },
      ]).join(" "),
    ).not.toMatch(/total of (year|fx rate|sku code)/i);
    expect(starterQuestions("cccccccc-cccc-cccc-cccc-cccccccccccc", ["From the model"], [
      { name: "kelopak_invoices" },
    ])).toEqual(["From the model"]);
    expect(starterQuestions("cccccccc-cccc-cccc-cccc-cccccccccccc", [], [])).toEqual([]);
    expect(starterQuestions("cccccccc-cccc-cccc-cccc-cccccccccccc", [], [
      {
        name: "kelopak_invoices",
        attributes: [
          { name: "amount", type: "decimal" },
          { name: "region", type: "varchar" },
        ],
      },
    ])).toEqual(chips);
    expect(SUGGESTED_QUESTIONS.some((q) => chips.includes(q))).toBe(false);
  });
});

describe("guide events", () => {
  it("delivers intro, tour, and dismiss to a subscriber", () => {
    const seen: string[] = [];
    const stop = onGuide((action) => seen.push(action));
    emitGuide("intro");
    emitGuide("tour");
    emitGuide("dismiss");
    stop();
    emitGuide("intro");
    expect(seen).toEqual(["intro", "tour", "dismiss"]);
  });
});

describe("Studio guide wiring", () => {
  it("anchors the intro slot, Guide replay, and live Studio targets", () => {
    const page = readFileSync(join(here, "../pages/StudioPage.tsx"), "utf8");
    expect(page).toMatch(/id="studio-guide-slot"/);
    expect(page).toMatch(/data-testid="studio-guide-open"/);
    expect(page).toMatch(/data-testid="studio-create"/);
    expect(page).toMatch(/data-testid="studio-certified"/);
    expect(page).toMatch(/data-tour="connect"/);
    const bar = readFileSync(join(here, "../components/TopBar.tsx"), "utf8");
    expect(bar).toMatch(/data-testid="studio-guide-replay"/);
    expect(bar).toMatch(/data-tour="space"/);
    expect(bar).toMatch(/productMode === "graphite" \|\| pathname === "\/studio"/);
    const guide = bar.slice(bar.indexOf("studio-guide-replay"), bar.indexOf("Replay the Studio intro"));
    expect(guide).toMatch(/flex h-11/);
    expect(guide).not.toMatch(/hidden lg:flex/);
    const host = readFileSync(join(here, "../components/studio/StudioGuideHost.tsx"), "utf8");
    expect(host).toMatch(/TryAskQuestions/);
    expect(host).toMatch(/ASK_KEY/);
    const shell = readFileSync(join(here, "../components/AppShell.tsx"), "utf8");
    expect(shell).toMatch(/StudioGuideHost/);
    const css = readFileSync(join(here, "../components/studio/pipelineIntro.css"), "utf8");
    expect(css).toMatch(/prefers-reduced-motion: reduce/);
    const tourCss = readFileSync(join(here, "../components/studio/studioTour.css"), "utf8");
    expect(tourCss).toMatch(/prefers-reduced-motion: reduce/);
  });
});
