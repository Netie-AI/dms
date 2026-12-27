/** Badge chip copy — shared by Badge and vitest.
 *
 * Extracted so the wording is pinnable. The chip is the whole trust signal: it
 * is the one part of an answer a viewer reads before deciding whether to
 * believe the number next to it.
 */

import type { AnswerConfidence, BadgeKind, ConfidenceLabel } from "@/lib/types";

export type BadgeTone = "ok" | "warn" | "mute";

export const BADGE_COPY = {
  L0_CERTIFIED: { label: "certified", tone: "ok" },
  L1_GOVERNED_METRIC: { label: "governed", tone: "ok" },
  L2_VALIDATED: { label: "generated — check sources", tone: "warn" },
  L2_ANOMALOUS: { label: "unusual result — verify", tone: "warn" },
  AI_SQL_RAN: { label: "AI SQL, not checked", tone: "warn" },
  // "abstain" was jargon wearing a grey chip, and on a projector a grey chip
  // reading "abstain" looks like the product failed. It did not fail: refusing
  // to answer rather than guessing is the thing being sold. The plain-language
  // framing already existed one click away in AnswerMessage ("No answer, on
  // purpose."); it belongs on the chip, where it is actually read.
  ABSTAIN: { label: "no answer — on purpose", tone: "mute" },
} as const satisfies Record<BadgeKind, { label: string; tone: BadgeTone }>;

/** True when this badge asserts the number beside it can be relied on. */
export function isConfident(kind: BadgeKind): boolean {
  return BADGE_COPY[kind].tone === "ok";
}

/** Serving kinds whose chip is not an ok-tone trust claim. */
export type UncheckedKind = {
  [K in BadgeKind]: (typeof BADGE_COPY)[K]["tone"] extends "ok" ? never : K;
}[BadgeKind];

/**
 * Calibration text allowed on an answer that already has a serving badge.
 * Unchecked SQL cannot be labeled "verified".
 */
export type CalibrationOnAnswer<K extends BadgeKind> = K extends UncheckedKind
  ? Exclude<ConfidenceLabel, "verified">
  : ConfidenceLabel;

/**
 * Exactly one chip. Each serving kind has one literal label, so a value cannot
 * be both "AI SQL, not checked" and "verified".
 */
export type AnswerStatus = {
  [K in BadgeKind]: {
    kind: K;
    label: (typeof BADGE_COPY)[K]["label"];
    tone: (typeof BADGE_COPY)[K]["tone"];
    measured: string | null;
  };
}[BadgeKind];

type NotCheckedLabel = {
  [K in BadgeKind]: (typeof BADGE_COPY)[K]["label"] extends `${string}not checked${string}`
    ? (typeof BADGE_COPY)[K]["label"]
    : never;
}[BadgeKind];

type VerifiedOnNotChecked = Extract<NotCheckedLabel, "verified" | `${string}verified${string}`>;
type UncheckedVerified = Extract<Extract<AnswerStatus, { kind: UncheckedKind }>, { label: "verified" }>;

/** Fails tsc if an unchecked status can also be "verified". */
const _oneStatus: [VerifiedOnNotChecked] extends [never]
  ? [UncheckedVerified] extends [never]
    ? true
    : never
  : never = true;
void _oneStatus;

/**
 * One verification status per answer. The serving badge is the chip.
 * Calibration never upgrades an unchecked path to "verified", so "not checked"
 * and "verified" cannot appear together.
 */
export function answerStatus(
  kind: BadgeKind,
  confidence?: Pick<AnswerConfidence, "label" | "measured"> | null,
): AnswerStatus {
  const measured = confidence?.measured ?? null;
  switch (kind) {
    case "L0_CERTIFIED":
      return { kind, label: BADGE_COPY.L0_CERTIFIED.label, tone: "ok", measured };
    case "L1_GOVERNED_METRIC":
      return { kind, label: BADGE_COPY.L1_GOVERNED_METRIC.label, tone: "ok", measured };
    case "L2_VALIDATED":
      return { kind, label: BADGE_COPY.L2_VALIDATED.label, tone: "warn", measured };
    case "L2_ANOMALOUS":
      return { kind, label: BADGE_COPY.L2_ANOMALOUS.label, tone: "warn", measured };
    case "AI_SQL_RAN":
      return { kind, label: BADGE_COPY.AI_SQL_RAN.label, tone: "warn", measured };
    case "ABSTAIN":
      return { kind, label: BADGE_COPY.ABSTAIN.label, tone: "mute", measured };
  }
}
