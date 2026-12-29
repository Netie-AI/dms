import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { WaitingFigure, clampOffset, makeFlakes, pupilOffset, stepSnow, type FigureMood } from "./WaitingFigure";

function seeded(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}

describe("WaitingFigure", () => {
  it("draws its own arch-shaped block with a face for every mood", () => {
    const moods: FigureMood[] = ["lookup", "read", "write", "check", "pleased", "sorry"];
    for (const mood of moods) {
      const markup = renderToStaticMarkup(createElement(WaitingFigure, { mood, still: true }));
      expect(markup).toContain("<svg");
      expect(markup).toContain('class="wf-body"');
      expect(markup).toContain("A22 22 0 0 1 54 30");
      expect(markup).toContain(`data-mood="${mood}"`);
      expect(markup).toContain('class="wf-mouth');
    }
  });

  it("is a still picture with reduced motion: no snow canvas, no press", () => {
    const markup = renderToStaticMarkup(createElement(WaitingFigure, { mood: "read", still: true }));
    expect(markup).toContain('data-still="1"');
    expect(markup).not.toContain("<canvas");
    expect(markup).toContain("disabled");
    expect(markup).toContain("wf-still");
  });

  it("says its mood in words for a screen reader and never a time left", () => {
    const markup = renderToStaticMarkup(createElement(WaitingFigure, { mood: "check", still: true }));
    expect(markup).toContain("Netie figure, checking.");
    expect(markup).not.toMatch(/left|remaining|%/);
  });

  it("snow parts around the pointer", () => {
    const flakes = [{ x: 50, y: 50, r: 1, vy: 0, drift: 0, phase: 0 }];
    stepSnow(flakes, 16, 100, 100, { x: 45, y: 50 });
    expect(flakes[0].x).toBeGreaterThan(50);
    const away = [{ x: 50, y: 50, r: 1, vy: 0, drift: 0, phase: 0 }];
    stepSnow(away, 16, 100, 100, null);
    expect(away[0].x).toBeCloseTo(50, 5);
  });

  it("eyes turn toward the pointer and stay inside the face", () => {
    const right = pupilOffset(0, 0, 500, 0);
    expect(right.x).toBeGreaterThan(2);
    expect(Math.hypot(right.x, right.y)).toBeLessThanOrEqual(2.4 + 1e-9);
    const up = pupilOffset(0, 0, 0, -500);
    expect(up.y).toBeLessThan(-2);
  });

  it("a drag stays inside its own slot, so it never covers the steps", () => {
    expect(clampOffset(500, 500, 104, 140, 64, 76)).toEqual({ x: 20, y: 0 });
    expect(clampOffset(-500, -500, 104, 140, 64, 76)).toEqual({ x: -20, y: -64 });
  });

  it("one snow step stays far under 4 ms", () => {
    const flakes = makeFlakes(18, 104, 140, seeded(7));
    const frames = 2000;
    const t0 = performance.now();
    for (let i = 0; i < frames; i += 1) stepSnow(flakes, 16.7, 104, 140, { x: 52, y: 70 });
    const per = (performance.now() - t0) / frames;
    expect(per).toBeLessThan(0.5);
  });
});
