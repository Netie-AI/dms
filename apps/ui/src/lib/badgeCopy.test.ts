import { describe, expect, expectTypeOf, it } from "vitest";
import {
  answerStatus,
  BADGE_COPY,
  isConfident,
  type AnswerStatus,
  type UncheckedKind,
} from "./badgeCopy";
import type { BadgeKind } from "@/lib/types";

const ALL: BadgeKind[] = [
  "L0_CERTIFIED",
  "L1_GOVERNED_METRIC",
  "L2_VALIDATED",
  "L2_ANOMALOUS",
  "AI_SQL_RAN",
  "ABSTAIN",
];

describe("badge copy", () => {
  it("covers every badge the envelope can carry", () => {
    for (const kind of ALL) {
      expect(BADGE_COPY[kind]?.label, `${kind} has no copy`).toBeTruthy();
      expect(BADGE_COPY[kind].label).not.toContain("\u2014");
      expect(BADGE_COPY[kind].label).not.toMatch(/AI SQL/i);
    }
  });

  it("does not label an abstention with bare jargon", () => {
    const label = BADGE_COPY.ABSTAIN.label;
    expect(label).not.toBe("abstain");
    expect(label.toLowerCase()).toContain("on purpose");
  });

  it("never dresses an abstention as confidence", () => {
    expect(isConfident("ABSTAIN")).toBe(false);
    expect(BADGE_COPY.ABSTAIN.tone).not.toBe("ok");
  });

  it("keeps generated answers visibly weaker than governed ones", () => {
    expect(isConfident("L0_CERTIFIED")).toBe(true);
    expect(isConfident("L1_GOVERNED_METRIC")).toBe(true);
    expect(isConfident("L2_VALIDATED")).toBe(false);
    expect(isConfident("L2_ANOMALOUS")).toBe(false);
    expect(isConfident("AI_SQL_RAN")).toBe(false);
    expect(BADGE_COPY.AI_SQL_RAN.tone).not.toBe("ok");
    expect(BADGE_COPY.L2_VALIDATED.label).toMatch(/check sources/i);
  });

  it("gives every badge a distinct label", () => {
    const labels = ALL.map((k) => BADGE_COPY[k].label);
    expect(new Set(labels).size).toBe(labels.length);
  });

  it("does not raise AI SQL to verified when calibration says verified", () => {
    const status = answerStatus("AI_SQL_RAN", { label: "verified", measured: "38/40" });
    expect(status.label).toBe("generated, not reviewed");
    expect(status.label.toLowerCase()).not.toContain("verified");
    expect(status.tone).toBe("warn");
    expect(status.kind).toBe("AI_SQL_RAN");
  });

  it("lowers a certified answer when calibration is unsure", () => {
    const status = answerStatus("L0_CERTIFIED", { label: "unsure", measured: null });
    expect(status.label).toBe("not sure yet");
    expect(status.tone).toBe("mute");
    expect(status.label.toLowerCase()).not.toContain("certified");
  });

  it("shows checked when a second query agreed, including on AI SQL", () => {
    const status = answerStatus("AI_SQL_RAN", { label: "checked", measured: "24/30" });
    expect(status.label).toBe("checked");
    expect(status.tone).toBe("warn");
  });

  it("makes verified unrepresentable on an unchecked serving path", () => {
    expectTypeOf<Extract<AnswerStatus["label"], "verified">>().toEqualTypeOf<never>();
    expectTypeOf<
      Extract<AnswerStatus, { kind: UncheckedKind; tone: "ok" }>
    >().toEqualTypeOf<never>();
    expectTypeOf<
      Extract<AnswerStatus, { kind: "AI_SQL_RAN"; label: "verified" | "certified" | "governed" }>
    >().toEqualTypeOf<never>();
    type Dual = AnswerStatus & { label: "verified" };
    expectTypeOf<Extract<Dual, { label: "generated, not reviewed" }>>().toEqualTypeOf<never>();
  });
});
