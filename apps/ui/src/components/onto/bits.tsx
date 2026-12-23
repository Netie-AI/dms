import type { ReactNode } from "react";

export const INPUT =
  "min-h-9 w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-2 text-sm max-lg:min-h-11 max-lg:text-base";

export function Button({
  children,
  onClick,
  main,
  disabled,
  testId,
}: {
  children: ReactNode;
  onClick: () => void;
  main?: boolean;
  disabled?: boolean;
  testId?: string;
}) {
  return (
    <button
      type="button"
      data-testid={testId}
      disabled={disabled}
      onClick={onClick}
      className={`min-h-9 border px-3 text-sm font-medium disabled:opacity-50 max-lg:min-h-11 ${
        main
          ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)] text-[var(--color-ink)]"
          : "border-[var(--color-line)] text-[var(--color-ink-muted)] hover:border-[var(--color-accent)] hover:text-[var(--color-ink)]"
      }`}
    >
      {children}
    </button>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block text-xs text-[var(--color-ink-muted)]">{label}</span>
      {children}
    </label>
  );
}

export function Problem({ text }: { text: string | null }) {
  return text ? (
    <p role="alert" className="mt-2 text-sm text-[var(--color-danger)]">
      {text}
    </p>
  ) : null;
}
