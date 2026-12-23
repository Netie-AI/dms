import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  changeSource,
  connectSource,
  copyNow,
  disconnectSource,
  fetchSources,
  hostHint,
  lookAgain,
  leftOutWhy,
  loginWords,
  meanwhile,
  statusLine,
  tableProblem,
  tableSize,
  testSource,
  type ConnectedSource,
  type SourceKindInfo,
  type SourceMode,
  type SourcePlace,
  type SourceProblem,
  type TestResult,
} from "@/lib/sources";

const FIELD =
  "mt-1 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-sm text-[var(--color-ink)]";
const LABEL = "block text-xs text-[var(--color-ink-muted)]";
const HEAD =
  "text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]";
const PLAIN =
  "border border-[var(--color-line)] px-3 py-1.5 text-xs text-[var(--color-ink)] hover:border-[var(--color-accent)] disabled:opacity-50 max-lg:min-h-11";
const MAIN =
  "border border-[var(--color-accent)] bg-[var(--color-accent)] px-3 py-1.5 text-xs font-medium text-[var(--color-on-accent)] hover:opacity-90 disabled:opacity-50 max-lg:min-h-11";

type Found = Extract<TestResult, { ok: true }>;

export function ProblemBox({ problem, children }: { problem: SourceProblem; children?: ReactNode }) {
  return (
    <div
      role="alert"
      data-testid="source-problem"
      data-code={problem.code}
      className="mt-3 border border-[var(--color-danger)]/40 px-3 py-2 text-sm"
    >
      <p className="font-medium text-[var(--color-danger)]">{problem.said}</p>
      <p className="mt-1 text-[var(--color-ink)]">{problem.fix}</p>
      {children}
    </div>
  );
}

export function TablePicker({
  found,
  picked,
  onPick,
}: {
  found: Found;
  picked: ReadonlySet<string>;
  onPick: (next: Set<string>) => void;
}) {
  const [filter, setFilter] = useState("");
  const usable = found.tables.filter((t) => !t.problem);
  const shown = found.tables.filter((t) => t.name.toLowerCase().includes(filter.toLowerCase()));
  const all = usable.every((t) => picked.has(t.name));
  const leftOut = found.left_out_count ?? found.left_out.length;
  const toggle = (name: string) => {
    const next = new Set(picked);
    if (!next.delete(name)) next.add(name);
    onPick(next);
  };
  return (
    <div data-testid="source-tables">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-[var(--color-ink)]">
          {picked.size} of {found.tables.length} chosen. Only these can be asked about.
        </p>
        <button
          type="button"
          className={PLAIN}
          onClick={() => onPick(all ? new Set() : new Set(usable.map((t) => t.name)))}
        >
          {all ? "Choose none" : "Choose all"}
        </button>
      </div>
      {found.tables.length > 12 && (
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className={FIELD}
          placeholder="Find a table"
          aria-label="Find a table"
        />
      )}
      <ul className="mt-2 max-h-72 overflow-y-auto border border-[var(--color-line)] max-lg:max-h-none">
        {shown.map((t) => (
          <li key={t.name} className="border-b border-[var(--color-line)] last:border-b-0">
            <label className="flex items-baseline gap-3 px-3 py-2 text-sm max-lg:min-h-11">
              <input
                type="checkbox"
                checked={picked.has(t.name)}
                disabled={!!t.problem}
                onChange={() => toggle(t.name)}
              />
              <span className="min-w-0 flex-1 break-words text-[var(--color-ink)]">{t.name}</span>
              <span className="shrink-0 text-xs tabular-nums text-[var(--color-ink-muted)]">
                {t.problem ? tableProblem(t.problem) : tableSize(t)}
              </span>
            </label>
          </li>
        ))}
        {shown.length === 0 && (
          <li className="px-3 py-3 text-sm text-[var(--color-ink-muted)]">No table has that name.</li>
        )}
      </ul>
      {found.listing_complete === false && (
        <p className="mt-2 text-xs text-[var(--color-warn)]">
          This place holds more files than DMS lists, so this is not all of them. Point the source at
          one folder.
        </p>
      )}
      {leftOut > 0 && (
        <details className="mt-2 text-xs text-[var(--color-ink-muted)]">
          <summary>
            {leftOut} {leftOut === 1 ? "file is" : "files are"} not a table
          </summary>
          <ul className="mt-1 space-y-1">
            {found.left_out.map((f) => (
              <li key={f.name} className="break-words">
                {f.name}: {leftOutWhy(f.why)}
              </li>
            ))}
            {leftOut > found.left_out.length && <li>and {leftOut - found.left_out.length} more</li>}
          </ul>
        </details>
      )}
    </div>
  );
}

export function SourceRow({
  source,
  busy,
  onCopy,
  onMode,
  onTables,
  onDisconnect,
  onLook,
}: {
  source: ConnectedSource;
  busy: boolean;
  onLook: (login: { user: string; password: string } | null) => Promise<TestResult | null>;
  onCopy: () => void;
  onMode: (mode: SourceMode) => void;
  onTables: (tables: string[]) => void;
  onDisconnect: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState(false);
  const [found, setFound] = useState<Found | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [failed, setFailed] = useState<SourceProblem | null>(null);
  const [relogin, setRelogin] = useState(false);
  const user = useRef<HTMLInputElement | null>(null);
  const secret = useRef<HTMLInputElement | null>(null);
  const words = loginWords(source.kind);
  const look = async (login: { user: string; password: string } | null) => {
    setFailed(null);
    const got = await onLook(login);
    if (secret.current) secret.current.value = "";
    if (!got) return;
    if (!got.ok) {
      setFailed(got.problem);
      return;
    }
    setRelogin(false);
    setPicked(new Set(got.tables.filter((t) => names.includes(t.name)).map((t) => t.name)));
    setFound(got);
  };
  const names = source.tables.map((t) => t.name);
  const other: SourceMode = source.mode === "live" ? "daily" : "live";
  return (
    <li data-testid="source-row" className="border-b border-[var(--color-line)] px-4 py-4 last:border-b-0">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="font-medium text-[var(--color-ink)]">{source.name}</p>
          <p className="mt-0.5 break-all text-xs text-[var(--color-ink-muted)]">
            {source.label}, {source.address}
          </p>
          <p data-testid="source-status" aria-live="polite" className="mt-1 text-sm text-[var(--color-ink)]">
            {statusLine(source)}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {source.mode === "daily" && (
            <button type="button" className={PLAIN} disabled={busy || source.copying} onClick={onCopy}>
              Copy now
            </button>
          )}
          <button
            type="button"
            className={PLAIN}
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
          >
            {open ? "Close" : "Change"}
          </button>
        </div>
      </div>
      {source.problem && (
        <ProblemBox problem={source.problem}>
          <p className="mt-1 text-[var(--color-ink-muted)]">{meanwhile(source)}</p>
        </ProblemBox>
      )}
      {source.missing.length > 0 && (
        <p className="mt-2 text-sm text-[var(--color-warn)]">
          Not found at the last copy: {source.missing.join(", ")}.
        </p>
      )}
      {open && (
        <div className="mt-3 space-y-3">
          {found ? (
            <div>
              <TablePicker found={found} picked={picked} onPick={setPicked} />
              <div className="mt-2 flex flex-wrap gap-2">
                <button
                  type="button"
                  className={MAIN}
                  disabled={busy || picked.size === 0}
                  onClick={() => {
                    onTables([...picked]);
                    setFound(null);
                  }}
                >
                  Use {picked.size === 1 ? "this table" : `these ${picked.size} tables`}
                </button>
                <button type="button" className={PLAIN} onClick={() => setFound(null)}>
                  Cancel
                </button>
              </div>
            </div>
          ) : (
          <ul className="border border-[var(--color-line)]">
            {source.tables.map((t) => (
              <li
                key={t.name}
                className="flex items-center justify-between gap-3 border-b border-[var(--color-line)] px-3 py-1.5 text-sm last:border-b-0"
              >
                <span className="min-w-0 break-words">{t.name}</span>
                <span className="flex shrink-0 items-center gap-3 text-xs text-[var(--color-ink-muted)]">
                  {t.rows !== null && `${t.rows.toLocaleString("en-US")} rows`}
                  {t.cut && <span className="text-[var(--color-danger)]">not all of it</span>}
                  {names.length > 1 && (
                    <button
                      type="button"
                      className="underline hover:text-[var(--color-danger)] max-lg:min-h-11"
                      disabled={busy}
                      aria-label={`Stop reading ${t.name}`}
                      onClick={() => onTables(names.filter((n) => n !== t.name))}
                    >
                      Remove
                    </button>
                  )}
                </span>
              </li>
            ))}
          </ul>
          )}
          {relogin && (
            <form
              data-testid="source-login"
              className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end"
              onSubmit={(e) => {
                e.preventDefault();
                void look({
                  user: user.current?.value.trim() ?? "",
                  password: secret.current?.value ?? "",
                });
              }}
            >
              <label className={LABEL}>
                {words.user}
                <input ref={user} required className={FIELD} autoComplete="off" autoCapitalize="none" />
              </label>
              <label className={LABEL}>
                {words.password}
                <input
                  ref={secret}
                  required
                  type="password"
                  className={FIELD}
                  autoComplete="new-password"
                />
              </label>
              <button type="submit" className={MAIN} disabled={busy}>
                Test and keep
              </button>
            </form>
          )}
          {failed && <ProblemBox problem={failed} />}
          <div className="flex flex-wrap items-center gap-2">
            {!found && (
              <button type="button" className={PLAIN} disabled={busy} onClick={() => void look(null)}>
                {busy ? "Looking" : "Choose tables"}
              </button>
            )}
            <button
              type="button"
              className={PLAIN}
              aria-expanded={relogin}
              onClick={() => setRelogin((v) => !v)}
            >
              Change the login
            </button>
            <button type="button" className={PLAIN} disabled={busy} onClick={() => onMode(other)}>
              {other === "daily" ? "Use a daily copy instead" : "Ask it live instead"}
            </button>
            {asking ? (
              <>
                <span className="text-sm text-[var(--color-ink)]">
                  Stop reading {source.name} and remove its copies from DMS?
                </span>
                <button type="button" className={PLAIN} disabled={busy} onClick={onDisconnect}>
                  Yes, disconnect
                </button>
                <button type="button" className={PLAIN} onClick={() => setAsking(false)}>
                  Keep it
                </button>
              </>
            ) : (
              <button type="button" className={PLAIN} onClick={() => setAsking(true)}>
                Disconnect
              </button>
            )}
          </div>
        </div>
      )}
    </li>
  );
}

const EMPTY = { host: "", port: "", database: "", user: "" };

export function ConnectForm({
  kinds,
  spaceId,
  onDone,
  onCancel,
}: {
  kinds: SourceKindInfo[];
  spaceId: string;
  onDone: () => void;
  onCancel?: () => void;
}) {
  const first = kinds.find((k) => k.available)?.kind ?? kinds[0]?.kind ?? "";
  const [kind, setKind] = useState(first);
  const [place, setPlace] = useState(EMPTY);
  const [line, setLine] = useState<SourcePlace["line"]>("verified");
  const secret = useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [found, setFound] = useState<Found | null>(null);
  const [problem, setProblem] = useState<SourceProblem | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [name, setName] = useState("");
  const [mode, setMode] = useState<SourceMode>("live");

  const info = kinds.find((k) => k.kind === kind);
  const words = loginWords(kind);

  /** What was tested is no longer what is in the form. */
  const changed = () => {
    setFound(null);
    setProblem(null);
    setErr(null);
  };
  const set = (key: keyof typeof EMPTY) => (value: string) => {
    setPlace((p) => ({ ...p, [key]: value }));
    changed();
  };
  const target = (): SourcePlace => ({
    kind,
    host: place.host.trim(),
    port: Number(place.port) || info?.port || 0,
    database: place.database.trim(),
    line,
  });

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setErr(null);
    try {
      await work();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "DMS did not answer. Try again.");
    } finally {
      setBusy(false);
    }
  };

  const onTest = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      setProblem(null);
      const got = await testSource(spaceId, target(), place.user.trim(), secret.current?.value ?? "");
      if (!got.ok) {
        setProblem(got.problem);
        return;
      }
      // Kept in the vault now. The page forgets it.
      if (secret.current) secret.current.value = "";
      setFound(got);
      setPicked(new Set());
      setName((n) => n || place.database.trim().split("/").pop() || "");
    });
  };

  const onConnect = () =>
    void run(async () => {
      if (!found) return;
      await connectSource(spaceId, {
        ...target(),
        name: name.trim(),
        login: found.login,
        tables: [...picked],
        mode,
      });
      onDone();
    });

  return (
    <div data-testid="source-form" className="px-4 py-4">
      <form onSubmit={onTest}>
        <fieldset>
          <legend className="text-sm font-medium text-[var(--color-ink)]">Where is the data?</legend>
          <div className="mt-2 flex flex-wrap gap-2">
            {kinds.map((k) => (
              <label
                key={k.kind}
                title={k.why || undefined}
                className={`inline-flex items-center gap-2 border px-3 py-2 text-sm max-lg:min-h-11 ${
                  kind === k.kind
                    ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]"
                    : "border-[var(--color-line)]"
                } ${k.available ? "" : "opacity-60"}`}
              >
                <input
                  type="radio"
                  name="source-kind"
                  value={k.kind}
                  checked={kind === k.kind}
                  disabled={!k.available}
                  onChange={() => {
                    setKind(k.kind);
                    changed();
                  }}
                />
                {k.label}
              </label>
            ))}
          </div>
          {kinds.some((k) => !k.available) && (
            <ul className="mt-2 text-xs text-[var(--color-ink-muted)]">
              {kinds
                .filter((k) => !k.available)
                .map((k) => (
                  <li key={k.kind}>
                    {k.label}: {k.why}
                  </li>
                ))}
            </ul>
          )}
        </fieldset>
        <div className="mt-4 grid gap-3 sm:grid-cols-[minmax(0,1fr)_7rem]">
          <label className={LABEL}>
            Address
            <input
              required
              value={place.host}
              onChange={(e) => set("host")(e.target.value)}
              placeholder={hostHint(kind)}
              className={FIELD}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
            />
          </label>
          <label className={LABEL}>
            Port
            <input
              value={place.port}
              onChange={(e) => set("port")(e.target.value.replace(/\D/g, ""))}
              placeholder={String(info?.port ?? "")}
              className={FIELD}
              inputMode="numeric"
            />
          </label>
        </div>
        <label className={`${LABEL} mt-3`}>
          {info?.place ?? "Database name"}
          <input
            required
            value={place.database}
            onChange={(e) => set("database")(e.target.value)}
            className={FIELD}
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
          />
        </label>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className={LABEL}>
            {words.user}
            <input
              required
              value={place.user}
              onChange={(e) => set("user")(e.target.value)}
              className={FIELD}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
            />
          </label>
          <label className={LABEL}>
            {words.password}
            <input
              ref={secret}
              type="password"
              required={!found}
              onChange={changed}
              placeholder={found ? "Kept in OpenVault" : ""}
              className={FIELD}
              autoComplete="new-password"
            />
          </label>
        </div>
        <p className="mt-2 text-xs text-[var(--color-ink-muted)]">
          {words.hint} It is kept in OpenVault and is not shown again.
        </p>
        <label className={`${LABEL} mt-3 sm:max-w-sm`}>
          Connection
          <select
            value={line}
            onChange={(e) => {
              setLine(e.target.value as SourcePlace["line"]);
              changed();
            }}
            className={FIELD}
          >
            <option value="verified">Encrypted, certificate checked</option>
            {!info?.files && <option value="encrypted">Encrypted, certificate not checked</option>}
            <option value="off">Not encrypted</option>
          </select>
        </label>
        {line === "off" && (
          <p className="mt-1 text-xs text-[var(--color-warn)]">
            The login and the data can be read by others on the network in between.
          </p>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button type="submit" className={found ? PLAIN : MAIN} disabled={busy || !info?.available}>
            {busy && !found ? "Testing" : found ? "Test again" : "Test the connection"}
          </button>
          {onCancel && (
            <button type="button" className={PLAIN} onClick={onCancel}>
              Cancel
            </button>
          )}
        </div>
      </form>
      {problem && <ProblemBox problem={problem} />}
      {found && (
        <div data-testid="source-found" className="mt-5 border-t border-[var(--color-line)] pt-4">
          <p className="mb-2 text-sm font-medium text-[var(--color-ink)]">
            It works. Which tables may this Space read?
          </p>
          <TablePicker found={found} picked={picked} onPick={setPicked} />
          <fieldset className="mt-4 space-y-2 text-sm text-[var(--color-ink)]">
            <legend className="font-medium">How should questions be answered?</legend>
            {(
              [
                ["live", "Live", "Every question asks the source itself, so figures are of this minute."],
                [
                  "daily",
                  "Daily copy",
                  "DMS copies these tables once a day and questions use the copy. Easier on a busy system.",
                ],
              ] as const
            ).map(([value, title, what]) => (
              <label key={value} className="flex items-baseline gap-2 max-lg:min-h-11">
                <input
                  type="radio"
                  name="source-mode"
                  checked={mode === value}
                  onChange={() => setMode(value)}
                />
                <span>
                  {title}. <span className="text-[var(--color-ink-muted)]">{what}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <label className={`${LABEL} mt-4 sm:max-w-sm`}>
            Name in this Space
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              className={FIELD}
              maxLength={80}
            />
          </label>
          <button
            type="button"
            className={`${MAIN} mt-4`}
            disabled={busy || picked.size === 0 || !name.trim()}
            onClick={onConnect}
          >
            {busy
              ? "Connecting"
              : `Connect ${picked.size} ${picked.size === 1 ? "table" : "tables"}`}
          </button>
        </div>
      )}
      {err && (
        <p role="alert" className="mt-3 text-sm text-[var(--color-danger)]">
          {err}
        </p>
      )}
    </div>
  );
}

/** Sources of one Space. Shown in Studio in place of the older extract form. */
export function SourcesPanel({
  spaceId,
  onCopied,
}: {
  spaceId: string | null;
  onCopied?: () => void | Promise<void>;
}) {
  const [kinds, setKinds] = useState<SourceKindInfo[]>([]);
  const [sources, setSources] = useState<ConnectedSource[] | null>(null);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!spaceId) return;
    try {
      const got = await fetchSources(spaceId);
      setKinds(got.kinds);
      setSources(got.sources);
      setErr(null);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "DMS did not answer. Try again.");
    }
  }, [spaceId]);

  useEffect(() => {
    setSources(null);
    setAdding(false);
    void load();
  }, [load]);

  const copying = sources?.some((s) => s.copying) ?? false;
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !copying) void onCopied?.();
    was.current = copying;
    if (!copying) return;
    const timer = window.setInterval(() => void load(), 2000);
    return () => window.clearInterval(timer);
  }, [copying, load, onCopied]);

  const act = async <T,>(work: Promise<T>): Promise<T | null> => {
    setBusy(true);
    try {
      const got = await work;
      await load();
      return got;
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "DMS did not answer. Try again.");
      return null;
    } finally {
      setBusy(false);
    }
  };

  const none = sources !== null && sources.length === 0;
  return (
    <section
      data-testid="sources-panel"
      aria-labelledby="sources-title"
      className="border border-[var(--color-line)] bg-[var(--color-surface)]/60"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--color-line)] px-4 py-2">
        <h2 id="sources-title" className={HEAD}>
          Connected sources
        </h2>
        {sources && !none && !adding && (
          <button type="button" className={PLAIN} onClick={() => setAdding(true)}>
            Connect another
          </button>
        )}
      </div>
      {!spaceId && (
        <p className="px-4 py-6 text-sm text-[var(--color-ink-muted)]">
          Choose a Space first. A source belongs to one Space.
        </p>
      )}
      {spaceId && sources === null && !err && (
        <p className="px-4 py-6 text-sm text-[var(--color-ink-muted)]">Loading</p>
      )}
      {err && (
        <p role="alert" className="px-4 py-3 text-sm text-[var(--color-danger)]">
          {err}
        </p>
      )}
      {spaceId && sources && sources.length > 0 && (
        <ul>
          {sources.map((s) => (
            <SourceRow
              key={s.source_id}
              source={s}
              busy={busy}
              onLook={(login) => act(lookAgain(spaceId, s.source_id, login))}
              onCopy={() => void act(copyNow(spaceId, s.source_id))}
              onMode={(mode) => void act(changeSource(spaceId, s.source_id, { mode }))}
              onTables={(tables) => void act(changeSource(spaceId, s.source_id, { tables }))}
              onDisconnect={() => void act(disconnectSource(spaceId, s.source_id))}
            />
          ))}
        </ul>
      )}
      {spaceId && (none || adding) && (
        <div className={none ? "" : "border-t border-[var(--color-line)]"}>
          {none && (
            <p className="px-4 pt-4 text-sm text-[var(--color-ink-muted)]">
              Connect a database or a folder of files, and this Space can answer from it. DMS only
              reads.
            </p>
          )}
          <ConnectForm
            key={`${spaceId}-${sources?.length ?? 0}`}
            kinds={kinds}
            spaceId={spaceId}
            onDone={() => {
              setAdding(false);
              void load();
            }}
            onCancel={none ? undefined : () => setAdding(false)}
          />
        </div>
      )}
    </section>
  );
}
