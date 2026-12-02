import { useEffect, useState } from "react";
import { useApp, type ChatMessage } from "@/context/AppContext";
import { createFailure } from "@/lib/createCopy";
import { CreatePreview, type CreatePart } from "./CreatePreview";
import { CreateProgress, type CreateTick } from "./CreateProgress";
import "./createSurface.css";

const STATUS_PATH = "/api/v1/studio/create/status";

type Part = CreatePart;
type Artifact = {
  kind?: string;
  title?: string;
  parts?: Part[];
  style?: { colours?: string; fonts?: string; logo?: string; tone?: string };
};
type Spend = { tokens?: number | null; usd?: number | null; steps?: number };
type Session = {
  session_id: string;
  step: string;
  shown: boolean;
  kind?: string;
  catalog?: { name: string }[];
  artifact: Artifact | null;
  versions?: { id: number; note: string }[];
  current_version?: number;
  issues: string[];
  estimate?: { tokens?: number | null; cost?: number | null };
  spend?: Spend;
  message?: string | null;
  warning?: string | null;
  stopped?: string | null;
  score?: { create: number; direct: number; holds: boolean } | null;
};

const FORMATS = ["app", "slides", "doc"] as const;
const FORMAT_COPY: Record<(typeof FORMATS)[number], { title: string; lede: string }> = {
  app: { title: "App", lede: "A screen the team can run" },
  slides: { title: "Slides", lede: "A deck you can present" },
  doc: { title: "Doc", lede: "A brief you can send" },
};
const TEMPLATES = ["plain", "brief", "bold"] as const;
const TOOLS = ["run_sql", "fetch_ontology", "chart", "render_doc", "sign_request", "save_artifact"];

function meter(spend?: Spend): string {
  if (!spend) return "n/a";
  const tokens = spend.tokens == null ? "n/a" : String(spend.tokens);
  const usd = spend.usd == null ? "n/a" : String(spend.usd);
  return `Live cost: ${tokens} tokens, ${usd} USD, ${spend.steps ?? 0} steps`;
}

export function CreateSurface({ spaceId }: { spaceId: string | null }) {
  const [enabled, setEnabled] = useState(false);
  const [contextOn, setContextOn] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    fetch(STATUS_PATH, { signal: ctrl.signal })
      .then((res) => (res.ok ? res.json() : { enabled: false }))
      .then((body: { enabled?: boolean; context?: boolean }) => {
        setEnabled(body.enabled === true);
        setContextOn(body.context === true);
      })
      .catch(() => {
        setEnabled(false);
        setContextOn(false);
      });
    return () => ctrl.abort();
  }, []);

  if (!enabled) return null;
  return <CreateStudio spaceId={spaceId} contextOn={contextOn} />;
}

type Listed = { id: string; title: string; summary: string };

export function CreateStudio({
  spaceId,
  contextOn = false,
}: {
  spaceId: string | null;
  contextOn?: boolean;
}) {
  const [kind, setKind] = useState<(typeof FORMATS)[number]>("app");
  const [goal, setGoal] = useState("");
  const [audience, setAudience] = useState("");
  const [style, setStyle] = useState("");
  const [template, setTemplate] = useState<(typeof TEMPLATES)[number]>("plain");
  const [colours, setColours] = useState("");
  const [fonts, setFonts] = useState("");
  const [logo, setLogo] = useState("");
  const [tone, setTone] = useState("");
  const [example, setExample] = useState("");
  const [guide, setGuide] = useState("");
  const [tools, setTools] = useState<Record<string, boolean>>({});
  const [inputs, setInputs] = useState<string[]>([]);
  const [sectionId, setSectionId] = useState("");
  const [instruction, setInstruction] = useState("");
  const [dmsKey, setDmsKey] = useState("");
  const [ovKey, setOvKey] = useState("");
  const [savedChats, setSavedChats] = useState<Listed[]>([]);
  const [savedProjects, setSavedProjects] = useState<Listed[]>([]);
  const [pickedChats, setPickedChats] = useState<string[]>([]);
  const [pickedProject, setPickedProject] = useState("");
  const [qTone, setQTone] = useState("");
  const [qLength, setQLength] = useState("");
  const [qData, setQData] = useState("");
  const [shareActor, setShareActor] = useState("");
  const [projectName, setProjectName] = useState("");
  const [projectSummary, setProjectSummary] = useState("");
  const { messages } = useApp();
  const [session, setSession] = useState<Session | null>(null);
  const [thinking, setThinking] = useState("");
  const [ticks, setTicks] = useState<CreateTick[]>([]);
  const [error, setError] = useState("");

  function headers(): Record<string, string> {
    const out: Record<string, string> = { "Content-Type": "application/json" };
    if (dmsKey.trim()) out.Authorization = `Bearer ${dmsKey.trim()}`;
    if (ovKey.trim()) out["X-OpenVault-Key"] = ovKey.trim();
    return out;
  }

  async function post(path: string, body?: unknown, method = "POST"): Promise<Session> {
    const res = await fetch(path, {
      method,
      headers: headers(),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const detail = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(createFailure(detail));
    }
    return detail as Session;
  }

  async function run(label: string, work: () => Promise<Session>) {
    setThinking(label);
    setTicks([{ step: "generate", label, status: "started", t_ms: 0 }]);
    setError("");
    try {
      setSession(await work());
    } catch (exc) {
      setError(createFailure(exc instanceof Error ? exc.message : "create_failed"));
    } finally {
      setThinking("");
    }
  }

  function toggleTool(name: string) {
    setTools((prev) => ({ ...prev, [name]: prev[name] === false }));
  }

  function toggleInput(name: string) {
    setInputs((prev) => (prev.includes(name) ? prev.filter((item) => item !== name) : [...prev, name]));
  }

  function toggleChat(id: string) {
    setPickedChats((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  }

  async function readJson(path: string, body?: unknown, method = "POST"): Promise<Record<string, unknown>> {
    const res = await fetch(path, {
      method,
      headers: headers(),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const detail = (await res.json().catch(() => ({}))) as { detail?: string };
    if (!res.ok) throw new Error(createFailure(detail));
    return detail as Record<string, unknown>;
  }

  async function loadContext() {
    const body = await readJson("/api/v1/studio/create/context", undefined, "GET");
    setSavedChats((body.chats as Listed[]) ?? []);
    setSavedProjects((body.projects as Listed[]) ?? []);
  }

  function sessionChats(): { key: string; title: string; summary: string; sql: string[]; rows: Record<string, unknown>[] }[] {
    const found = [];
    for (let i = 0; i < messages.length; i += 1) {
      const item = messages[i];
      if (item.role !== "user") continue;
      const next: ChatMessage | undefined = messages[i + 1];
      const envelope = next && next.role === "assistant" ? next.envelope : null;
      found.push({
        key: item.id,
        title: item.text.slice(0, 80),
        summary: (envelope?.text ?? "").slice(0, 400),
        sql: envelope?.sql_used ? [envelope.sql_used.slice(0, 500)] : [],
        rows: (envelope?.rows ?? []).slice(0, 8),
      });
    }
    return found;
  }

  async function saveSessionChat(item: ReturnType<typeof sessionChats>[number]) {
    const saved = await readJson("/api/v1/studio/create/context/chats", {
      title: item.title,
      summary: item.summary,
      sql: item.sql,
      results: item.rows.length ? [{ rows: item.rows }] : [],
      schema_map: [],
      ontology: [],
    });
    if (typeof saved.id === "string") toggleChat(saved.id);
    await loadContext();
  }

  const catalog = session?.catalog ?? [];

  useEffect(() => {
    if (!thinking || !session?.session_id) return;
    const ctrl = new AbortController();
    const pull = () => {
      void fetch(`/api/v1/studio/create/sessions/${encodeURIComponent(session.session_id)}/progress`, {
        headers: headers(),
        signal: ctrl.signal,
      })
        .then((res) => (res.ok ? res.json() : null))
        .then((body: { ticks?: CreateTick[]; label?: string } | null) => {
          if (!body || !Array.isArray(body.ticks) || body.ticks.length === 0) return;
          setTicks(body.ticks);
        })
        .catch(() => undefined);
    };
    pull();
    const id = window.setInterval(pull, 1000);
    return () => {
      ctrl.abort();
      window.clearInterval(id);
    };
  }, [thinking, session?.session_id, dmsKey, ovKey]);

  return (
    <section className="create-surface" data-testid="create-surface">
      <p className="create-kicker">Create</p>
      <h2 className="create-title">Make the work from this Space</h2>
      <p className="create-lede">
        The provider writes the {FORMAT_COPY[kind].title.toLowerCase()}. DMS checks the result. Your
        OpenVault key routes the model.
      </p>
      {thinking ? <CreateProgress label={thinking} ticks={ticks} /> : null}
      <div className="create-actions" role="group" aria-label="Format">
        {FORMATS.map((item) => (
          <button
            key={item}
            type="button"
            className={item === kind ? "create-action is-selected" : "create-action"}
            aria-pressed={item === kind}
            data-testid={`create-format-${item}`}
            disabled={Boolean(session)}
            onClick={() => setKind(item)}
          >
            <strong>{FORMAT_COPY[item].title}</strong>
            <span>{FORMAT_COPY[item].lede}</span>
          </button>
        ))}
      </div>
      <label className="create-field">
        Goal
        <input value={goal} onChange={(event) => setGoal(event.target.value)} />
      </label>
      <label className="create-field">
        Audience
        <input value={audience} onChange={(event) => setAudience(event.target.value)} />
      </label>
      <label className="create-field">
        Style prompt
        <textarea value={style} onChange={(event) => setStyle(event.target.value)} />
      </label>
      <label className="create-field">
        Super guide
        <textarea value={guide} onChange={(event) => setGuide(event.target.value)} />
      </label>
      <label className="create-field">
        Template
        <select value={template} onChange={(event) => setTemplate(event.target.value as typeof template)}>
          {TEMPLATES.map((item) => (
            <option key={item} value={item}>
              {item}
            </option>
          ))}
        </select>
      </label>
      <label className="create-field">
        Brand colours
        <input value={colours} onChange={(event) => setColours(event.target.value)} />
      </label>
      <label className="create-field">
        Brand fonts
        <input value={fonts} onChange={(event) => setFonts(event.target.value)} />
      </label>
      <label className="create-field">
        Logo
        <input value={logo} onChange={(event) => setLogo(event.target.value)} />
      </label>
      <label className="create-field">
        Tone
        <input value={tone} onChange={(event) => setTone(event.target.value)} />
      </label>
      <label className="create-field">
        Example output
        <textarea value={example} onChange={(event) => setExample(event.target.value)} />
      </label>
      <fieldset className="create-card">
        <legend>Tools</legend>
        {TOOLS.map((name) => (
          <label key={name}>
            <input
              type="checkbox"
              checked={tools[name] !== false}
              onChange={() => toggleTool(name)}
            />
            {name}
          </label>
        ))}
      </fieldset>
      {contextOn ? (
        <fieldset className="create-card">
          <legend>Context</legend>
          <p className="create-lede">
            Enter both keys below, then load. You only see your chats and projects, or ones shared to you.
          </p>
          <label className="create-field">
            Tone
            <input value={qTone} onChange={(event) => setQTone(event.target.value)} />
          </label>
          <label className="create-field">
            Length
            <input value={qLength} onChange={(event) => setQLength(event.target.value)} />
          </label>
          <label className="create-field">
            Data to include
            <input value={qData} onChange={(event) => setQData(event.target.value)} />
          </label>
          <button
            type="button"
            className="create-go"
            onClick={() => {
              setError("");
              void loadContext().catch((exc: unknown) =>
                setError(createFailure(exc instanceof Error ? exc.message : "create_failed")),
              );
            }}
          >
            Load my chats and projects
          </button>
          {sessionChats().map((item) => (
            <label key={item.key}>
              <input type="checkbox" onChange={() => void saveSessionChat(item)} />
              {item.title || "Chat"}
            </label>
          ))}
          {savedChats.map((item) => (
            <label key={item.id}>
              <input
                type="checkbox"
                checked={pickedChats.includes(item.id)}
                onChange={() => toggleChat(item.id)}
              />
              {item.title || "Chat"}
            </label>
          ))}
          <label className="create-field">
            Project
            <select value={pickedProject} onChange={(event) => setPickedProject(event.target.value)}>
              <option value="">None</option>
              {savedProjects.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title || "Project"}
                </option>
              ))}
            </select>
          </label>
          <label className="create-field">
            New project name
            <input value={projectName} onChange={(event) => setProjectName(event.target.value)} />
          </label>
          <label className="create-field">
            New project summary
            <input value={projectSummary} onChange={(event) => setProjectSummary(event.target.value)} />
          </label>
          <button
            type="button"
            className="create-go"
            onClick={() =>
              void readJson("/api/v1/studio/create/context/projects", {
                name: projectName,
                summary: projectSummary,
                schema_map: [],
                ontology: [],
              }).then(() => loadContext())
            }
          >
            Save project
          </button>
          <label className="create-field">
            Share selected with
            <input value={shareActor} onChange={(event) => setShareActor(event.target.value)} />
          </label>
          <button
            type="button"
            className="create-go"
            onClick={() => {
              const id = pickedChats[0] || pickedProject;
              const kind = pickedChats[0] ? "chat" : "project";
              if (!id || !shareActor.trim()) return;
              void readJson(`/api/v1/studio/create/context/${kind}/${id}/share`, {
                share_with: shareActor.trim(),
              });
            }}
          >
            Share
          </button>
        </fieldset>
      ) : null}
      <label className="create-field">
        DMS key
        <input value={dmsKey} onChange={(event) => setDmsKey(event.target.value)} />
      </label>
      <label className="create-field">
        OpenVault key
        <input value={ovKey} onChange={(event) => setOvKey(event.target.value)} />
      </label>
      <button
        type="button"
        className="create-go"
        disabled={!spaceId || !goal.trim() || !audience.trim()}
        onClick={() =>
          run("Opening", async () => {
            if (guide.trim()) {
              const saved = await fetch("/api/v1/studio/create/guide", {
                method: "PUT",
                headers: headers(),
                body: JSON.stringify({ guides: { [kind]: guide } }),
              });
              if (!saved.ok) {
                const detail = await saved.json().catch(() => ({}));
                throw new Error(createFailure(detail));
              }
            }
            const context = contextOn
              ? {
                  chat_ids: pickedChats,
                  project_id: pickedProject,
                  questionnaire: {
                    audience,
                    goal,
                    tone: qTone,
                    length: qLength,
                    must_include: qData
                      .split(",")
                      .map((item) => item.trim())
                      .filter(Boolean),
                  },
                }
              : undefined;
            return post("/api/v1/studio/create/sessions", {
              space_id: spaceId,
              kind,
              goal,
              audience,
              style,
              template,
              brand_colours: colours,
              brand_fonts: fonts,
              brand_logo: logo,
              brand_tone: tone,
              inputs,
              examples: example.trim() ? [{ name: "example", body: example }] : [],
              tools,
              context,
            });
          })
        }
      >
        Continue
      </button>
      {catalog.length ? (
        <fieldset className="create-card">
          <legend>Inputs</legend>
          {catalog.map((row) => (
            <label key={row.name}>
              <input
                type="checkbox"
                checked={inputs.includes(row.name)}
                onChange={() => toggleInput(row.name)}
              />
              {row.name}
            </label>
          ))}
        </fieldset>
      ) : null}
      {session ? (
        <button
          type="button"
          className="create-go"
          onClick={() =>
            run("Asking the generator", () =>
              post(`/api/v1/studio/create/sessions/${session.session_id}/generate`, { inputs })
            )
          }
        >
          Preview
        </button>
      ) : null}
      {session?.estimate ? (
        <p className="create-estimate">
          Estimate {session.estimate.tokens ?? "n/a"} tokens, {session.estimate.cost ?? "n/a"} USD
        </p>
      ) : null}
      {session?.spend ? <p className="create-spend">{meter(session.spend)}</p> : null}
      {session?.warning ? <p className="create-warn">{session.warning}</p> : null}
      {session?.score ? (
        <p className="create-note">
          Score {session.score.create} against a direct ask {session.score.direct}
        </p>
      ) : null}
      {session?.message ? <p className="create-note">{session.message}</p> : null}
      {session?.issues?.length ? (
        <p className="create-fail" data-testid="create-fail">
          {createFailure(session.issues[0])}
        </p>
      ) : null}
      {session?.artifact ? (
        <CreatePreview
          kind={session.kind || kind}
          artifact={{
            kind: session.artifact.kind,
            title: session.artifact.title,
            parts: session.artifact.parts,
          }}
          onPick={setSectionId}
        />
      ) : null}
      {session?.shown ? (
        <>
          <label className="create-field">
            Section
            <input value={sectionId} onChange={(event) => setSectionId(event.target.value)} />
          </label>
          <label className="create-field">
            Edit instruction
            <textarea value={instruction} onChange={(event) => setInstruction(event.target.value)} />
          </label>
          <button
            type="button"
            className="create-go"
            disabled={!sectionId.trim() || !instruction.trim()}
            onClick={() =>
              run("Editing", () =>
                post(`/api/v1/studio/create/sessions/${session.session_id}/edit`, {
                  section_id: sectionId,
                  instruction,
                })
              )
            }
          >
            Apply edit
          </button>
          <ul>
            {(session.versions ?? []).map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  className="create-quiet"
                  onClick={() =>
                    run("Restoring", () =>
                      post(`/api/v1/studio/create/sessions/${session.session_id}/restore`, {
                        version_id: item.id,
                      })
                    )
                  }
                >
                  Restore {item.id}
                </button>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="create-go"
            onClick={() =>
              run("Saving", () => post(`/api/v1/studio/create/sessions/${session.session_id}/confirm`))
            }
          >
            Confirm
          </button>
        </>
      ) : null}
      {error ? (
        <p className="create-fail" data-testid="create-fail">
          {error}
        </p>
      ) : null}
    </section>
  );
}
