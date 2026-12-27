import type { BadgeKind, ConfidenceLabel } from "@/lib/types";
import {
  BADGE_COPY,
  type AnswerStatus,
  type BadgeTone,
  type CalibrationOnAnswer,
} from "@/lib/badgeCopy";

export function Badge({ kind }: { kind: BadgeKind }) {
  const { label, tone } = BADGE_COPY[kind];
  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium tracking-wide ${chipClass(tone)}`}
    >
      <span aria-hidden className="h-1.5 w-1.5 rounded-sm bg-current" />
      {label}
    </span>
  );
}

/**
 * The one chip an answer may show. Pass `answerStatus(...)` so the value has
 * exactly one label; a second chip cannot be typed next to it.
 */
export function VerificationBadge({ status }: { status: AnswerStatus }) {
  const title = status.measured
    ? `${status.label}: measured ${status.measured} correct`
    : status.label;
  return (
    <span
      data-testid="verification-badge"
      title={title}
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium tracking-wide ${chipClass(status.tone)}`}
    >
      <span aria-hidden className="h-1.5 w-1.5 rounded-sm bg-current" />
      {status.label}
    </span>
  );
}

function chipClass(tone: BadgeTone): string {
  return tone === "ok"
    ? "text-[var(--color-badge-ok)] bg-[var(--color-accent-soft)]"
    : tone === "warn"
      ? "text-[var(--color-badge-warn)] bg-[var(--color-warn-soft)]"
      : "text-[var(--color-badge-mute)] bg-[var(--color-paper-2)]";
}

const CONFIDENCE_COPY: Record<ConfidenceLabel, { label: string; tone: BadgeTone }> = {
  verified: { label: "verified", tone: "ok" },
  checked: { label: "checked", tone: "warn" },
  unsure: { label: "unsure", tone: "mute" },
};

/**
 * Calibration chip. The serving badge is required so "verified" is not a
 * legal label on an unchecked path (AI_SQL_RAN and the other warn/mute kinds).
 */
export function ConfidenceBadge<K extends BadgeKind>(props: {
  badge: K;
  label: CalibrationOnAnswer<K>;
  measured?: string | null;
}) {
  const { label, measured } = props;
  const { label: text, tone } = CONFIDENCE_COPY[label];
  const title = measured ? `${text}: measured ${measured} correct` : `${text}: not measured yet`;
  return (
    <span
      data-testid="confidence-badge"
      data-confidence={label}
      data-measured={measured ?? ""}
      title={title}
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium tracking-wide ${chipClass(tone)}`}
    >
      <span aria-hidden className="h-1.5 w-1.5 rounded-sm bg-current" />
      {text}
    </span>
  );
}
