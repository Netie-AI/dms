import { describe, expect, it } from "vitest";
import { SUGGESTED_QUESTIONS } from "./fixtures";
import {
  creamSafeHref,
  parseTourRecord,
  serializeTourRecord,
  tourIsCreamSafe,
  tourQuestions,
  tourSteps,
} from "./firstRunTour";
import { CEO_NAV_IDS } from "./productMode";

describe("first-run tour record", () => {
  it("treats a missing key as the first visit", () => {
    expect(parseTourRecord(null)).toEqual({ status: "open", step: 0 });
    expect(parseTourRecord("")).toEqual({ status: "open", step: 0 });
  });

  it("round-trips skip and a mid-tour step", () => {
    expect(parseTourRecord(serializeTourRecord({ status: "done" }))).toEqual({ status: "done" });
    expect(parseTourRecord(serializeTourRecord({ status: "open", step: 2 }))).toEqual({
      status: "open",
      step: 2,
    });
  });
});

describe("first-run tour steps", () => {
  it("reuses existing starter questions and does not add a new list", () => {
    expect(tourQuestions(undefined)).toEqual([...SUGGESTED_QUESTIONS]);
    expect(tourQuestions(["  How many orders?  "])).toEqual(["How many orders?"]);
    expect(tourQuestions(undefined).some((q) => q.includes("categoty"))).toBe(false);
  });

  it("cream Ask mode never targets a hidden nav item", () => {
    const steps = tourSteps({ mode: "cream", readyGuide: true, includeCreate: true });
    expect(steps.map((s) => s.id)).toEqual(["ask", "data", "trust", "create"]);
    expect(steps.every((s) => s.href !== "/studio")).toBe(true);
    expect(steps.every((s) => s.href !== "/ontology")).toBe(true);
    expect(steps.every((s) => s.href !== "/admin")).toBe(true);
    expect(tourIsCreamSafe(steps)).toBe(true);
    const hrefs = steps.map((s) => s.href).filter((h): h is string => h != null);
    const creamPaths = new Set(CEO_NAV_IDS.map((id) => (id === "chat" ? "/" : `/${id}`)));
    creamPaths.add("/");
    for (const href of hrefs) expect(creamPaths.has(href)).toBe(true);
  });

  it("Operate mode can open ReadyGuide on Studio when the flag is on", () => {
    const steps = tourSteps({ mode: "graphite", readyGuide: true, includeCreate: true });
    expect(steps[0]).toMatchObject({ id: "guide", href: "/studio" });
    expect(creamSafeHref("graphite", "/studio")).toBe("/studio");
    expect(creamSafeHref("cream", "/studio")).toBe("/library");
  });

  it("still runs when ReadyGuide is off", () => {
    const off = tourSteps({ mode: "cream", readyGuide: false, includeCreate: true });
    expect(off.map((s) => s.id)).toEqual(["ask", "data", "trust", "create"]);
    expect(off.length).toBeGreaterThanOrEqual(4);
    expect(off.length).toBeLessThanOrEqual(6);
  });

  it("omits Create when that surface is off", () => {
    const steps = tourSteps({ mode: "cream", readyGuide: false, includeCreate: false });
    expect(steps.map((s) => s.id)).toEqual(["ask", "data", "trust"]);
  });

  it("does not lecture about ledgers or Operate", () => {
    const steps = tourSteps({ mode: "cream", readyGuide: true, includeCreate: true });
    const blob = steps.map((s) => `${s.title} ${s.body}`).join("\n");
    expect(blob).not.toMatch(/ledger/i);
    expect(blob).not.toMatch(/Operate/i);
    expect(blob).not.toMatch(/hash chain/i);
  });
});
