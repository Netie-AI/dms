import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { AnswerBlock, askLive, type Side } from "@/components/business/LiveAnswer";
import { useApp } from "@/context/AppContext";
import {
  askBare, fetchContextMap, layout, plainLabels, spellingsIn, starters, tablesIn,
  type ContextMap, type MapTable,
} from "@/lib/contextLens";
import { useIsLg } from "@/lib/viewport";

export function ContextPage() {
  const { activeSpaceId, activeSpace } = useApp();
  const [map, setMap] = useState<ContextMap | null>(null);
  const [error, setError] = useState("");
  const [question, setQuestion] = useState("");
  const [asked, setAsked] = useState("");
  const [without, setWithout] = useState<Side | null>(null);
  const [withIt, setWithIt] = useState<Side | null>(null);
  const space = useRef(activeSpaceId);
  space.current = activeSpaceId;

  useEffect(() => {
    setMap(null); setError(""); setAsked(""); setWithout(null); setWithIt(null);
    if (!activeSpaceId) return;
    const stop = new AbortController();
    fetchContextMap(activeSpaceId, stop.signal)
      .then(setMap)
      .catch((e: unknown) => { if (!stop.signal.aborted) setError(e instanceof Error ? e.message : String(e)); });
    return () => stop.abort();
  }, [activeSpaceId]);

  const busy = without?.state === "waiting" || withIt?.state === "waiting";
  const run = async (q: string) => {
    const id = activeSpaceId;
    if (!id || !q.trim() || busy) return;
    const started = Date.now();
    const wait: Side = { state: "waiting", text: "", started };
    setQuestion(q); setAsked(q); setWithout(wait); setWithIt(wait);
    const left = askBare(id, q)
      .then((b): Side => ({
        state: b.failed ? "failed" : "done",
        text: b.failed ? "It ran out of tries without an answer." : b.text,
        sql: b.sql ?? undefined,
        seconds: b.seconds,
        started,
      }))
      .catch((): Side => ({ state: "failed", text: "This side did not get through. Try again.", started }))
      .then((s) => { if (space.current === id) setWithout(s); });
    const right = askLive(q, id, started).then((s) => { if (space.current === id) setWithIt(s); });
    await Promise.all([left, right]);
  };

  const sql = withIt?.state === "done" ? [withIt.sql ?? "", ...(withIt.looked ?? []).map((l) => l.sql)].join("\n") : "";
  const used = useMemo(() => (map && sql ? tablesIn(sql, map.tables) : new Set<string>()), [map, sql]);
  const spelled = map && sql ? spellingsIn(sql, map) : [];
  const read = map ? map.tables.filter((t) => t.definitions && used.has(t.name)) : [];
  const labels = useMemo(() => plainLabels(map?.tables ?? []), [map]);

  return (
    <div className="biz h-full overflow-y-auto">
      <div className="mx-auto max-w-6xl px-4 py-7 lg:px-10 lg:py-12">
        <h1 className="max-w-[22ch] text-[2rem] leading-[1.08] font-bold tracking-[-0.02em] text-balance lg:text-[3.1rem]">
          The same AI, before and after it knows your business
        </h1>
        {!activeSpaceId ? <p className="mt-4 text-[17px]">Choose a Space at the top of the screen to begin.</p> : null}
        {error ? <p className="mt-4 text-[var(--biz-bad)]" role="alert">{error}</p> : null}
        {activeSpaceId ? (
          <form onSubmit={(e: FormEvent) => { e.preventDefault(); void run(question); }} className="biz-sheet mt-7">
            <label htmlFor="ctx-ask" className="font-semibold">Ask {activeSpace?.name ?? "this business"} a question</label>
            <div className="mt-2 flex gap-2">
              <input id="ctx-ask" value={question} onChange={(e) => setQuestion(e.target.value)} className="min-w-0 flex-1 border border-[var(--biz-soft)] bg-transparent px-3 py-2" autoComplete="off" />
              <button className="biz-main shrink-0" disabled={busy || !question.trim()}>Ask both</button>
            </div>
            {map && starters(map).length ? (
              <p className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-[15px]">
                {starters(map).map((q) => <button key={q} type="button" disabled={busy} className="biz-link text-left" onClick={() => void run(q)}>{q}</button>)}
              </p>
            ) : null}
          </form>
        ) : null}

        {asked && without && withIt ? (
          <section aria-label="Two answers" className="mt-4 grid gap-4 lg:grid-cols-2">
            <div className="biz-sheet" data-testid="without">
              <h2 className="text-lg font-bold">Without your context</h2>
              <p className="mt-1 mb-4 text-sm text-[var(--biz-soft)]">Sees table and column names, and can run queries.</p>
              <AnswerBlock side={without} waiting="Guessing its way through" />
            </div>
            <div className="biz-sheet" data-testid="with">
              <h2 className="text-lg font-bold">With your context</h2>
              <p className="mt-1 mb-4 text-sm text-[var(--biz-soft)]">Also knows your definitions, spellings and how tables join.</p>
              <AnswerBlock side={withIt} waiting="Checking your definitions" />
              {withIt.state === "done" && (read.length || spelled.length) ? (
                <div className="mt-4 bg-[var(--biz-yellow)] px-4 py-3 text-[15px]">
                  <p className="font-semibold">What made the difference</p>
                  {read.length ? <p>It read your {read.map((t) => labels.get(t.name)).join(", ")} first.</p> : null}
                  {spelled.map((s) => <p key={s.table + s.column + s.values[0]}>It counted {s.values.join(" and ")} together.</p>)}
                </div>
              ) : null}
            </div>
          </section>
        ) : null}

        {map?.tables.length ? <Knows map={map} used={used} labels={labels} /> : null}
        {map && !map.tables.length ? <p className="mt-6">This Space has no data yet.</p> : null}
      </div>
    </div>
  );
}

function Knows({ map, used, labels }: { map: ContextMap; used: Set<string>; labels: Map<string, string> }) {
  const isLg = useIsLg();
  const [open, setOpen] = useState<string | null>(null);
  const picked = map.tables.find((t) => t.name === open) ?? null;
  const [W, H] = [820, Math.min(640, 340 + map.tables.length * 20)];
  const spots = useMemo(() => layout(map.tables, map.links, W, H), [map, W, H]);
  const key = new Map(map.tables.map((t) => [t.name.toLowerCase(), t.name]));
  return (
    <section className="mt-12">
      <h2 className="text-2xl font-bold">What the AI knows about this business</h2>
      <p className="mt-2 max-w-prose text-[17px] leading-relaxed">
        {map.tables.length} tables, {map.links.length} links between them, {map.terms.length} definitions and {map.spellings.length} sets of spellings.
        {used.size ? " The tables behind your last answer are filled in." : " Pick a table to look inside."}
      </p>
      <div className="mt-5 grid gap-4 lg:grid-cols-[1fr_20rem]">
        {isLg ? (
          <div className="biz-sheet self-start !p-2">
            <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" role="group" aria-label="Tables and how they link">
              {map.links.map((l, i) => {
                const [a, b] = [spots.get(key.get(l.from.toLowerCase()) ?? ""), spots.get(key.get(l.to.toLowerCase()) ?? "")];
                if (!a || !b) return null;
                const lit = used.has(key.get(l.from.toLowerCase())!) && used.has(key.get(l.to.toLowerCase())!);
                return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={lit ? "var(--biz-blue)" : "var(--biz-soft)"} strokeOpacity={lit ? 1 : 0.4} strokeWidth={lit ? 2.5 : 1.25} />;
              })}
              {map.tables.map((t) => {
                const s = spots.get(t.name)!;
                const text = labels.get(t.name) ?? t.label;
                const w = Math.min(Math.max(text.length * 8.4 + 30, 78), 176);
                const lit = used.has(t.name);
                return (
                  <g key={t.name} role="button" tabIndex={0} aria-pressed={open === t.name} aria-label={`${text}, ${t.rows} rows`} className="cursor-pointer"
                    onClick={() => setOpen(t.name)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(t.name); } }}>
                    <rect x={s.x - w / 2} y={s.y - 19} width={w} height={38} rx={3}
                      fill={lit ? "var(--biz-blue)" : t.definitions ? "var(--biz-yellow)" : "var(--biz-sheet)"}
                      stroke={open === t.name || lit ? "var(--biz-blue)" : "var(--biz-soft)"} strokeWidth={open === t.name ? 3 : 1.25} />
                    <text x={s.x} y={s.y + 5} textAnchor="middle" fontSize="15" fontWeight="600" fill={lit ? "var(--biz-sheet)" : "var(--biz-ink)"}>
                      {text.length > 18 ? `${text.slice(0, 17)}…` : text}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {map.tables.map((t) => (
              <li key={t.name}>
                <button onClick={() => setOpen(open === t.name ? null : t.name)} aria-pressed={open === t.name}
                  className={`rounded-[3px] border px-3 py-2 text-[15px] font-semibold ${used.has(t.name) ? "border-[var(--biz-blue)] bg-[var(--biz-blue)] text-[var(--biz-sheet)]" : `border-[var(--biz-soft)] ${t.definitions ? "bg-[var(--biz-yellow)]" : "bg-[var(--biz-sheet)]"}`}`}>
                  {labels.get(t.name)}
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="biz-sheet self-start lg:max-h-[620px] lg:overflow-y-auto">{picked ? <Inside table={picked} map={map} labels={labels} /> : <Terms map={map} />}</div>
      </div>
      {picked ? <button className="biz-link mt-3 text-sm" onClick={() => setOpen(null)}>Back to definitions</button> : null}
    </section>
  );
}

function Terms({ map }: { map: ContextMap }) {
  return (
    <div>
      <h3 className="text-lg font-bold">Definitions</h3>
      {map.terms.length ? (
        <dl className="mt-3 space-y-3 text-[15px]">{map.terms.map((t, i) => <div key={i}><dt className="font-semibold">{t.name}</dt><dd className="leading-snug text-[var(--biz-soft)]">{t.text}</dd></div>)}</dl>
      ) : <p className="mt-2 text-[15px] text-[var(--biz-soft)]">None yet. Add a sheet with two columns, a word and what it means here, and the AI follows it.</p>}
      {map.spellings.length ? <h3 className="mt-6 text-lg font-bold">Written more than one way</h3> : null}
      <ul className="mt-2 space-y-1 text-[15px] text-[var(--biz-soft)]">{map.spellings.map((s, i) => <li key={i}>{s.values.join(", ")}</li>)}</ul>
    </div>
  );
}

function Inside({ table, map, labels }: { table: MapTable; map: ContextMap; labels: Map<string, string> }) {
  const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
  const names = new Map([...labels].map(([k, v]) => [k.toLowerCase(), v]));
  const joins = map.links.filter((l) => same(l.from, table.name) || same(l.to, table.name));
  return (
    <div>
      <h3 className="text-lg font-bold">{labels.get(table.name)}</h3>
      <p className="text-sm text-[var(--biz-soft)]">{table.rows.toLocaleString("en-MY")} rows</p>
      {joins.length ? <p className="mt-3 text-[15px]">Links to {joins.map((l) => names.get((same(l.from, table.name) ? l.to : l.from).toLowerCase())).join(", ")}</p> : null}
      <ul className="mt-3 space-y-2 text-[15px]">
        {table.columns.map((c) => (
          <li key={c.name} className="border-t border-[var(--biz-rule)] pt-2">
            <span className="font-semibold break-words">{c.name}</span>
            {c.values ? <span className="block text-sm leading-snug text-[var(--biz-soft)]">{c.values.join(", ")}</span> : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
