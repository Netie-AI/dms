import { pathFromStages, type PathStep } from "./pathFromStages";
import type { AskStageEvent } from "@/components/studio/AskStages";

type Props = {
  events: AskStageEvent[];
  steps?: PathStep[];
};

/**
 * Compact linear path. Wren AI "answer preparation steps" is the pattern only
 * (AGPL UI, no code or strings copied). A graph is not used: retries are one
 * extra row. React Flow is the swap if a branched graph is later required.
 */
export function PathView({ events, steps }: Props) {
  const list = steps ?? pathFromStages(events);
  if (!list.length) return null;
  return (
    <ol
      data-testid="answer-path"
      className="mt-3 flex flex-wrap gap-x-2 gap-y-1 text-xs text-[var(--color-ink-muted)]"
    >
      {list.map((step, index) => (
        <li
          key={step.id}
          data-testid="answer-path-step"
          data-path-step={step.id}
          data-status={step.status}
          className="flex items-center gap-2"
        >
          {index > 0 ? (
            <span aria-hidden="true" className="text-[var(--color-line)]">
              /
            </span>
          ) : null}
          <span className="text-[var(--color-ink)]">{step.label}</span>
        </li>
      ))}
    </ol>
  );
}
