import { useCallback, useEffect, useMemo, useState } from "react";
import { useFeature } from "@/lib/features";
import "./SkillRunnerPanel.css";

const STATUS_PATH = "/api/v1/studio/skill-runner/status";
const PACKS_PATH = "/api/v1/studio/skill-runner/packs";
const RUN_PATH = "/api/v1/studio/skill-runner/run";
const RUNS_PATH = "/api/v1/studio/skill-runner/runs";

const STAGE_ORDER = ["Load Skill", "Inspect Space", "Pure-AI Execute", "Verify Output"] as const;

export type SkillCard = {
  pack_id: string;
  skill_id: string;
  name: string;
  description: string;
  declared_connectors: string[];
};

export type SkillPack = {
  pack_id: string;
  name: string;
  description: string;
  declared_connectors?: string[];
  skills: SkillCard[];
};

export type SkillStepView = {
  name: string;
  status: string;
  detail?: string;
};

export type SkillRunView = {
  run_id: string;
  pack_id: string;
  skill_id: string;
  space_id: string;
  status: string;
  steps: SkillStepView[];
  answer_markdown: string;
  verified_sql: string[];
  recommended_actions: string[];
  audit_digest: string;
  created_at: string;
  proof?: boolean;
};

export async function fetchSkillRunnerEnabled(signal?: AbortSignal): Promise<boolean> {
  const res = await fetch(STATUS_PATH, { signal });
  if (!res.ok) return false;
  const body = (await res.json()) as { enabled?: boolean };
  return body.enabled === true;
}

export async function fetchSkillPacks(signal?: AbortSignal): Promise<SkillPack[]> {
  const res = await fetch(PACKS_PATH, { signal });
  if (!res.ok) return [];
  const body = (await res.json()) as { packs?: SkillPack[] };
  return Array.isArray(body.packs) ? body.packs : [];
}

export async function fetchSkillRuns(
  spaceId: string,
  signal?: AbortSignal,
): Promise<SkillRunView[]> {
  const query = spaceId ? `?space_id=${encodeURIComponent(spaceId)}` : "";
  const res = await fetch(`${RUNS_PATH}${query}`, { signal });
  if (!res.ok) return [];
  const body = (await res.json()) as { runs?: SkillRunView[] };
  return Array.isArray(body.runs) ? body.runs : [];
}

export async function postSkillRun(payload: {
  pack_id: string;
  skill_id: string;
  space_id: string;
  prompt: string;
}): Promise<SkillRunView | { error: string }> {
  const res = await fetch(RUN_PATH, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = (await res.json().catch(() => ({}))) as SkillRunView & { detail?: string };
  if (!res.ok) {
    return { error: typeof body.detail === "string" ? body.detail : "skill_run_failed" };
  }
  return body;
}

function stageClass(status: string): string {
  if (status === "done") return "is-done";
  if (status === "failed") return "is-failed";
  if (status === "running" || status === "pending") return status === "running" ? "is-running" : "";
  return "";
}

export function SkillRunnerView({
  enabled,
  packs,
  query,
  onQuery,
  selected,
  onSelect,
  onClose,
  prompt,
  onPrompt,
  onRun,
  running,
  error,
  result,
  history,
  spaceId,
}: {
  enabled: boolean;
  packs: SkillPack[];
  query: string;
  onQuery: (value: string) => void;
  selected: SkillCard | null;
  onSelect: (skill: SkillCard) => void;
  onClose: () => void;
  prompt: string;
  onPrompt: (value: string) => void;
  onRun: () => void;
  running: boolean;
  error: string;
  result: SkillRunView | null;
  history: SkillRunView[];
  spaceId: string | null;
}) {
  const needle = query.trim().toLowerCase();
  const grouped = useMemo(() => {
    return packs
      .map((pack) => ({
        ...pack,
        skills: pack.skills.filter((skill) => {
          if (!needle) return true;
          const hay = `${skill.name} ${skill.description} ${pack.name}`.toLowerCase();
          return hay.includes(needle);
        }),
      }))
      .filter((pack) => pack.skills.length > 0);
  }, [packs, needle]);

  if (!enabled) return null;

  const steps: SkillStepView[] = result?.steps?.length
    ? result.steps
    : running
      ? STAGE_ORDER.map((name, index) => ({
          name,
          status: index === 0 ? "running" : "pending",
        }))
      : [];

  return (
    <section data-testid="skill-runner-panel" className="skill-runner">
      <p className="skill-runner-kicker">Studio</p>
      <h2 className="skill-runner-title">Skills registry</h2>
      <p className="skill-runner-lede">
        Load any skill pack and run it live against this Space. The model writes the
        SQL and the answer from the granted schema.
      </p>
      <div className="skill-runner-toolbar">
        <input
          data-testid="skill-runner-search"
          className="skill-runner-search"
          value={query}
          onChange={(event) => onQuery(event.target.value)}
          placeholder="Search skills"
          aria-label="Search skills"
        />
      </div>
      {packs.length === 0 ? (
        <p data-testid="skill-runner-empty" className="skill-runner-empty">
          No skill packs yet. Set DMS_SKILL_PACKS_DIR to a folder with skills/ and
          SKILL.md files, then reload.
        </p>
      ) : grouped.length === 0 ? (
        <p data-testid="skill-runner-empty" className="skill-runner-empty">
          No skills match that search.
        </p>
      ) : (
        grouped.map((pack) => (
          <div key={pack.pack_id} className="skill-runner-pack" data-testid={`skill-pack-${pack.pack_id}`}>
            <p className="skill-runner-pack-name">{pack.name}</p>
            <div className="skill-runner-grid">
              {pack.skills.map((skill) => (
                <article
                  key={`${skill.pack_id}:${skill.skill_id}`}
                  className="skill-runner-card"
                  data-testid={`skill-card-${skill.skill_id}`}
                >
                  <strong>{skill.name}</strong>
                  <p>{skill.description}</p>
                  {skill.declared_connectors.length > 0 && (
                    <div className="skill-runner-badges">
                      {skill.declared_connectors.map((item) => (
                        <span key={item} className="skill-runner-badge">
                          {item}
                        </span>
                      ))}
                    </div>
                  )}
                  <button
                    type="button"
                    className="skill-runner-run"
                    data-testid={`skill-run-${skill.skill_id}`}
                    onClick={() => onSelect(skill)}
                  >
                    Run Skill
                  </button>
                </article>
              ))}
            </div>
          </div>
        ))
      )}

      {selected && (
        <>
          <button
            type="button"
            className="skill-runner-drawer-scrim"
            aria-label="Close skill runner"
            onClick={onClose}
          />
          <aside className="skill-runner-drawer" data-testid="skill-runner-drawer">
            <button type="button" className="skill-runner-close" onClick={onClose}>
              Close
            </button>
            <p className="skill-runner-kicker">Live run</p>
            <h3>{selected.name}</h3>
            <p className="skill-runner-lede">{selected.description}</p>
            <label className="skill-runner-field">
              Prompt
              <textarea
                data-testid="skill-runner-prompt"
                value={prompt}
                onChange={(event) => onPrompt(event.target.value)}
                placeholder="Optional question or parameters for this Space"
              />
            </label>
            <button
              type="button"
              className="skill-runner-go"
              data-testid="skill-runner-go"
              disabled={running || !spaceId}
              onClick={onRun}
            >
              {running ? "Running…" : "Run"}
            </button>
            {!spaceId && (
              <p className="skill-runner-empty">Pick a Space before running a skill.</p>
            )}
            {error && (
              <p data-testid="skill-runner-error" className="skill-runner-error" role="alert">
                {error}
              </p>
            )}
            {steps.length > 0 && (
              <ol className="skill-runner-stages" data-testid="skill-runner-stages">
                {steps.map((step) => (
                  <li
                    key={step.name}
                    className={`skill-runner-stage ${stageClass(step.status)}`.trim()}
                    data-testid={`skill-stage-${step.name}`}
                  >
                    {step.name}
                    {step.detail ? ` · ${step.detail}` : ""}
                  </li>
                ))}
              </ol>
            )}
            {result?.proof === true && (
              <span className="skill-runner-proof" data-testid="skill-runner-proof">
                Verified proof
              </span>
            )}
            {result?.answer_markdown && (
              <div className="skill-runner-answer" data-testid="skill-runner-answer">
                {result.answer_markdown}
              </div>
            )}
            {result?.verified_sql?.map((sql) => (
              <pre key={sql} className="skill-runner-sql" data-testid="skill-runner-sql">
                {sql}
              </pre>
            ))}
            {result?.recommended_actions?.length ? (
              <ul className="skill-runner-actions" data-testid="skill-runner-actions">
                {result.recommended_actions.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            ) : null}
            {result?.audit_digest && (
              <p className="skill-runner-audit" data-testid="skill-runner-audit">
                Audit {result.audit_digest}
              </p>
            )}
            <div className="skill-runner-history" data-testid="skill-runner-history">
              <h4>Recent runs</h4>
              {history.length === 0 ? (
                <p className="skill-runner-lede">No runs in this Space yet.</p>
              ) : (
                <ol>
                  {history.map((row) => (
                    <li key={row.run_id} data-testid={`skill-history-${row.run_id}`}>
                      {row.skill_id} · {row.status}
                    </li>
                  ))}
                </ol>
              )}
            </div>
          </aside>
        </>
      )}
    </section>
  );
}

export function SkillRunnerPanel({ spaceId }: { spaceId: string | null }) {
  const [enabled, setEnabled] = useState(false);
  const [packs, setPacks] = useState<SkillPack[]>([]);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<SkillCard | null>(null);
  const [prompt, setPrompt] = useState("");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<SkillRunView | null>(null);
  const [history, setHistory] = useState<SkillRunView[]>([]);

  const on = useFeature("skill_runner");
  useEffect(() => {
    if (!on) return;
    const ctrl = new AbortController();
    void fetchSkillRunnerEnabled(ctrl.signal)
      .then(async (ready) => {
        if (!ready) {
          setEnabled(false);
          return;
        }
        const loaded = await fetchSkillPacks(ctrl.signal);
        setPacks(loaded);
        setEnabled(true);
      })
      .catch(() => setEnabled(false));
    return () => ctrl.abort();
  }, [on]);

  const refreshHistory = useCallback(async () => {
    if (!spaceId) {
      setHistory([]);
      return;
    }
    setHistory(await fetchSkillRuns(spaceId));
  }, [spaceId]);

  useEffect(() => {
    if (!enabled) return;
    void refreshHistory();
  }, [enabled, refreshHistory]);

  const onRun = useCallback(async () => {
    if (!selected || !spaceId) return;
    setRunning(true);
    setError("");
    const outcome = await postSkillRun({
      pack_id: selected.pack_id,
      skill_id: selected.skill_id,
      space_id: spaceId,
      prompt,
    });
    setRunning(false);
    if ("error" in outcome) {
      setError(outcome.error);
      return;
    }
    setResult(outcome);
    await refreshHistory();
  }, [prompt, refreshHistory, selected, spaceId]);

  if (!on || !enabled) return null;
  return (
    <SkillRunnerView
      enabled={enabled}
      packs={packs}
      query={query}
      onQuery={setQuery}
      selected={selected}
      onSelect={(skill) => {
        setSelected(skill);
        setResult(null);
        setError("");
        setPrompt("");
      }}
      onClose={() => setSelected(null)}
      prompt={prompt}
      onPrompt={setPrompt}
      onRun={() => void onRun()}
      running={running}
      error={error}
      result={result}
      history={history}
      spaceId={spaceId}
    />
  );
}
