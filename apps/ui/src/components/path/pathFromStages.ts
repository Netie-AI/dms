import type { AskStageEvent } from "@/components/studio/AskStages";

export type PathStep = {
  id: string;
  label: string;
  status: string;
};

const PATH_STEPS: { id: string; label: string; stages: readonly string[] }[] = [
  { id: "understood", label: "understood the question", stages: ["understand"] },
  { id: "sources", label: "picked sources", stages: ["retrieve", "find", "fetch"] },
  { id: "wrote", label: "wrote the query", stages: ["plan", "generate", "write"] },
  { id: "checked_sql", label: "checked it", stages: ["validate"] },
  { id: "ran", label: "ran it", stages: ["run"] },
  { id: "checked_result", label: "checked the result", stages: ["check", "vote", "answer"] },
];

function lastStatus(events: AskStageEvent[], stages: readonly string[]): string {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    if (stages.includes(events[i].stage)) return events[i].status;
  }
  return "done";
}

/**
 * Compact path from stage events already on the envelope or the ask stream.
 * Steps that never ran are omitted. No invented stages.
 */
export function pathFromStages(events: AskStageEvent[]): PathStep[] {
  if (!events.length) return [];
  const seen = new Set(events.map((event) => event.stage));
  const steps: PathStep[] = [];
  for (const spec of PATH_STEPS) {
    if (!spec.stages.some((stage) => seen.has(stage))) continue;
    steps.push({
      id: spec.id,
      label: spec.label,
      status: lastStatus(events, spec.stages),
    });
  }
  if (seen.has("retry") || seen.has("escalate")) {
    steps.push({
      id: "retry",
      label: "retried the query",
      status: lastStatus(events, ["retry", "escalate"]),
    });
  }
  return steps;
}

/** FAKE envelope field `ask_stages`, else any `stages` array of events. */
export function readAskStages(env: { ask_stages?: unknown; stages?: unknown }): AskStageEvent[] {
  const raw = Array.isArray(env.ask_stages)
    ? env.ask_stages
    : Array.isArray(env.stages)
      ? env.stages
      : [];
  const out: AskStageEvent[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const row = item as { stage?: unknown; t_ms?: unknown; status?: unknown };
    if (typeof row.stage !== "string" || typeof row.t_ms !== "number") continue;
    out.push({
      stage: row.stage,
      t_ms: row.t_ms,
      status: typeof row.status === "string" ? row.status : "",
    });
  }
  return out;
}
