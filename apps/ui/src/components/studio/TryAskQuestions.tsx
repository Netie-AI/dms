/**
 * Three tap-to-ask questions after the guest demo and Studio tour.
 * Flat 2D. No animation. Hidden when there is nothing to ask.
 */

type Props = {
  questions: string[];
  onAsk: (question: string) => void;
  onDismiss?: () => void;
};

export function TryAskQuestions({ questions, onAsk, onDismiss }: Props) {
  const three = questions.map((q) => q.trim()).filter(Boolean).slice(0, 3);
  if (!three.length) return null;
  return (
    <section
      data-testid="try-ask"
      className="border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-4"
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
        Try a question
      </p>
      <p className="mt-2 text-sm text-[var(--color-ink-muted)]">
        One tap asks it in this Space, using the tables that are already loaded.
      </p>
      <ul className="mt-3 grid gap-2">
        {three.map((q) => (
          <li key={q}>
            <button
              type="button"
              data-testid="try-ask-chip"
              onClick={() => onAsk(q)}
              className="h-11 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-left text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)]"
            >
              {q}
            </button>
          </li>
        ))}
      </ul>
      {onDismiss ? (
        <button
          type="button"
          data-testid="try-ask-dismiss"
          onClick={onDismiss}
          className="mt-3 h-11 text-sm text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
        >
          Not now
        </button>
      ) : null}
    </section>
  );
}
