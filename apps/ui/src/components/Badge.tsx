import type { BadgeKind, ConfidenceLabel } from "@/lib/types";
import { ASKS_LABEL, BADGE_COPY, type BadgeTone } from "@/lib/badgeCopy";

/** ``asks``: the answer is a card that asks the person to choose (NO-DEAD-END-01). */
export function Badge({ kind, asks = false }: { kind: BadgeKind; asks?: boolean }) {
  const { label: plain, tone } = BADGE_COPY[kind];
  const label = asks && kind === "ABSTAIN" ? ASKS_LABEL : plain;
  const color =
    tone === "ok"
      ? "text-[var(--color-badge-ok)] bg-[var(--color-accent-soft)]"
      : tone === "warn"
        ? "text-[var(--color-badge-warn)] bg-[var(--color-warn-soft)]"
        : "text-[var(--color-badge-mute)] bg-[var(--color-paper-2)]";
  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium tracking-wide ${color}`}
    >
      <span aria-hidden className="h-1.5 w-1.5 rounded-sm bg-current" />
      {label}
    </span>
  );
}

const CONFIDENCE_COPY: Record<ConfidenceLabel, { label: string; tone: BadgeTone }> = {
  verified: { label: "verified", tone: "ok" },
  checked: { label: "checked", tone: "warn" },
  unsure: { label: "unsure", tone: "mute" },
};

/**
 * Small Studio / Chat chip for the calibration label. No em dash.
 * The hover shows the measured count behind the label, never a set number.
 */
export function ConfidenceBadge({
  label,
  measured,
}: {
  label: ConfidenceLabel;
  measured?: string | null;
}) {
  const { label: text, tone } = CONFIDENCE_COPY[label];
  const title = measured ? `${text}: measured ${measured} correct` : `${text}: not measured yet`;
  const color =
    tone === "ok"
      ? "text-[var(--color-badge-ok)] bg-[var(--color-accent-soft)]"
      : tone === "warn"
        ? "text-[var(--color-badge-warn)] bg-[var(--color-warn-soft)]"
        : "text-[var(--color-badge-mute)] bg-[var(--color-paper-2)]";
  return (
    <span
      data-testid="confidence-badge"
      data-confidence={label}
      data-measured={measured ?? ""}
      title={title}
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium tracking-wide ${color}`}
    >
      <span aria-hidden className="h-1.5 w-1.5 rounded-sm bg-current" />
      {text}
    </span>
  );
}
