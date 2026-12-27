/** Badge chip copy - shared by Badge and vitest.
 *
 * The chip is the whole trust signal: it is the one part of an answer a
 * viewer reads before deciding whether to believe the number next to it.
 */

import type { AnswerConfidence, BadgeKind, ConfidenceLabel } from "@/lib/types";

export type BadgeTone = "ok" | "warn" | "mute";

/**
 * Serving-only copy (InsightProofCard and similar). Answer chips use
 * `answerStatus`, which also folds in calibration.
 *
 * Backend (packages/executor/dms_executor/confidence.py):
 * - AI_SQL_RAN: the model wrote SQL, it ran on granted tables, Cortex did
 *   not validate the query. Provenance ai. Not a steward-certified path.
 * - verified: a saved verified query re-ran live, L0_CERTIFIED, or the
 *   served figure matches a source column total in the include rows.
 * - checked: model SQL ran, a second independent SQL agreed within
 *   tolerance, and the existing checker passed.
 * - unsure: anything else (unchecked, cutoff, abstained).
 *
 * Weaker calibration lowers the chip. Calibration never raises an
 * unchecked serving path (AI_SQL_RAN / L2 / abstain) to verified.
 */
export const BADGE_COPY = {
  L0_CERTIFIED: { label: "certified", tone: "ok" },
  L1_GOVERNED_METRIC: { label: "governed", tone: "ok" },
  L2_VALIDATED: { label: "generated, check sources", tone: "warn" },
  L2_ANOMALOUS: { label: "unusual result, check it", tone: "warn" },
  AI_SQL_RAN: { label: "generated, not reviewed", tone: "warn" },
  ABSTAIN: { label: "no answer, on purpose", tone: "mute" },
} as const satisfies Record<BadgeKind, { label: string; tone: BadgeTone }>;

/** True when this badge asserts the number beside it can be relied on. */
export function isConfident(kind: BadgeKind): boolean {
  return BADGE_COPY[kind].tone === "ok";
}

export type UncheckedKind = {
  [K in BadgeKind]: (typeof BADGE_COPY)[K]["tone"] extends "ok" ? never : K;
}[BadgeKind];

type Measured = { measured: string | null };

/**
 * One chip. Each variant has one literal label, so "generated, not reviewed"
 * and "verified" cannot exist on the same value. Unchecked kinds have no ok
 * variant. AI_SQL_RAN may carry confidence "verified" (source-total match)
 * only on the capped "generated, not reviewed" chip.
 */
export type AnswerStatus =
  | {
      kind: "L0_CERTIFIED";
      confidence: "verified" | null;
      label: "certified";
      tone: "ok";
    } & Measured
  | {
      kind: "L1_GOVERNED_METRIC";
      confidence: "verified" | null;
      label: "governed";
      tone: "ok";
    } & Measured
  | {
      kind: "L0_CERTIFIED" | "L1_GOVERNED_METRIC" | "L2_VALIDATED" | "AI_SQL_RAN";
      confidence: "checked";
      label: "checked";
      tone: "warn";
    } & Measured
  | {
      kind: Exclude<BadgeKind, "ABSTAIN">;
      confidence: "unsure";
      label: "not sure yet";
      tone: "mute";
    } & Measured
  | {
      kind: "L2_VALIDATED";
      confidence: "verified" | null;
      label: "generated, check sources";
      tone: "warn";
    } & Measured
  | {
      kind: "L2_ANOMALOUS";
      confidence: "verified" | "checked" | null;
      label: "unusual result, check it";
      tone: "warn";
    } & Measured
  | {
      kind: "AI_SQL_RAN";
      confidence: "verified" | null;
      label: "generated, not reviewed";
      tone: "warn";
    } & Measured
  | {
      kind: "ABSTAIN";
      confidence: ConfidenceLabel | null;
      label: "no answer, on purpose";
      tone: "mute";
    } & Measured;

type RaisedToVerified = Extract<
  AnswerStatus,
  { kind: UncheckedKind; label: "verified" | "certified" | "governed" }
>;
type OkOnUnchecked = Extract<AnswerStatus, { kind: UncheckedKind; tone: "ok" }>;
type VerifiedChip = Extract<AnswerStatus["label"], "verified">;

/** Fails tsc if an unchecked path can display as verified or ok. */
const _oneStatus: [RaisedToVerified] extends [never]
  ? [OkOnUnchecked] extends [never]
    ? [VerifiedChip] extends [never]
      ? true
      : never
    : never
  : never = true;
void _oneStatus;

/**
 * Combine serving badge and calibration into one status.
 * Weaker confidence lowers. Unchecked serving never becomes verified.
 */
export function answerStatus(
  kind: BadgeKind,
  confidence?: Pick<AnswerConfidence, "label" | "measured"> | null,
): AnswerStatus {
  const measured = confidence?.measured ?? null;
  const cal = confidence?.label ?? null;

  if (kind === "ABSTAIN") {
    return {
      kind,
      confidence: cal,
      label: "no answer, on purpose",
      tone: "mute",
      measured,
    };
  }
  if (cal === "unsure") {
    return { kind, confidence: "unsure", label: "not sure yet", tone: "mute", measured };
  }
  if (cal === "checked") {
    if (kind === "L2_ANOMALOUS") {
      return {
        kind,
        confidence: "checked",
        label: "unusual result, check it",
        tone: "warn",
        measured,
      };
    }
    return { kind, confidence: "checked", label: "checked", tone: "warn", measured };
  }
  const verified = cal === "verified" ? "verified" : null;
  switch (kind) {
    case "L0_CERTIFIED":
      return { kind, confidence: verified, label: "certified", tone: "ok", measured };
    case "L1_GOVERNED_METRIC":
      return { kind, confidence: verified, label: "governed", tone: "ok", measured };
    case "L2_VALIDATED":
      return {
        kind,
        confidence: verified,
        label: "generated, check sources",
        tone: "warn",
        measured,
      };
    case "L2_ANOMALOUS":
      return {
        kind,
        confidence: verified,
        label: "unusual result, check it",
        tone: "warn",
        measured,
      };
    case "AI_SQL_RAN":
      return {
        kind,
        confidence: verified,
        label: "generated, not reviewed",
        tone: "warn",
        measured,
      };
  }
}
