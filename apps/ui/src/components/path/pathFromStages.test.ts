import { describe, expect, it } from "vitest";
import { FAKE_ASK_STAGES } from "@/lib/proofPathFixtures";
import { pathFromStages, readAskStages } from "./pathFromStages";

describe("pathFromStages", () => {
  it("maps known stages to the compact path and omits ones that never ran", () => {
    const steps = pathFromStages(FAKE_ASK_STAGES);
    expect(steps.map((step) => step.label)).toEqual([
      "understood the question",
      "picked sources",
      "wrote the query",
      "checked it",
      "ran it",
      "checked the result",
    ]);
    expect(pathFromStages([{ stage: "write", t_ms: 1, status: "done" }]).map((s) => s.id)).toEqual([
      "wrote",
    ]);
    expect(pathFromStages([])).toEqual([]);
  });

  it("adds a linear retry row when the stream retried, without a graph", () => {
    const steps = pathFromStages([
      { stage: "write", t_ms: 1, status: "done" },
      { stage: "retry", t_ms: 2, status: "rung2" },
      { stage: "run", t_ms: 3, status: "done" },
    ]);
    expect(steps.map((step) => step.id)).toContain("retry");
    expect(steps.find((step) => step.id === "retry")?.label).toBe("retried the query");
  });

  it("reads FAKE ask_stages off the envelope", () => {
    expect(readAskStages({ ask_stages: FAKE_ASK_STAGES })).toHaveLength(6);
    expect(readAskStages({ stages: [{ stage: "run", t_ms: 1, status: "done" }] })).toHaveLength(1);
    expect(readAskStages({})).toEqual([]);
  });
});
