import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AnswerBlock, askLive, type Side } from "@/components/business/LiveAnswer";
import { SeriesChart } from "@/components/business/SeriesChart";
import { RankBars, RowsTable } from "@/components/business/TileBody";
import { useApp } from "@/context/AppContext";
import {
  chooseTemplate, currencyOf, fetchBusiness, fitTile, followPoint, kpis, makeInsights, needsFit, outcome, pool, stopFollowing,
  type BusinessView, type Point, type Tile,
} from "@/lib/business";
import { useIsLg } from "@/lib/viewport";

const GROUPS = [
  ["all", "Everything"], ["sales", "Sales"], ["money", "Money"],
  ["customers", "Customers"], ["operations", "Stock and suppliers"],
  ["work", "Work"], ["leads", "Leads"],
] as const;
/** What each page is about, in the words of its reader. Trading is the page an older API means. */
const ABOUT: Record<string, { holds: string; ask: string }> = {
  trading: { holds: "Sales, money owed, customers, open deals, stock and suppliers.", ask: "Which customers in Penang owe us the most?" },
  service: { holds: "Work finished, open work, reviews, checks, leads, money in and spending.", ask: "Which work has been open the longest?" },
};
/** These have their own place above the grid, but only when they have figures to show. */
const PLACED = ["sales_by_month", "profit_by_month", "owed", "open_work"];
const NOUN: Record<string, string> = { work_by_week: "Finished", money_in_by_month: "Money in", spending_by_month: "Spending" };
const TONE: Record<Point["tone"], string> = {
  risk: "bg-[var(--biz-pink)]",
  chance: "bg-[var(--biz-yellow)]",
  steady: "bg-[var(--biz-sheet)]",
};
const HALF = new Set(["late_suppliers", "low_stock", "checks_now", "leads_by_stage", "leads_no_next_step", "spending_by_supplier"]);
const span = (t: Tile) => (t.kind === "series" ? "lg:col-span-6" : HALF.has(t.id) ? "lg:col-span-3" : t.kind === "rank" ? "lg:col-span-2" : "lg:col-span-4");

export function BusinessPage() {
  const { activeSpaceId, activeSpace, setProductMode } = useApp();
  const isLg = useIsLg();
  const navigate = useNavigate();
  const [view, setView] = useState<BusinessView | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<{ done: number; of: number } | "insights" | null>(null);
  const [group, setGroup] = useState<string>("all");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<Side | null>(null);
  const space = useRef(activeSpaceId);
  space.current = activeSpaceId;

  const load = useCallback(async (id: string) => {
    try {
      const next = await fetchBusiness(id);
      if (space.current === id) { setView(next); setError(""); }
      return next;
    } catch (e) {
      if (space.current === id) setError(e instanceof Error ? e.message : String(e));
      return null;
    }
  }, []);

  useEffect(() => {
    setView(null); setError(""); setAnswer(null); setBusy(null);
    if (activeSpaceId) void load(activeSpaceId);
  }, [activeSpaceId, load]);

  const advise = async (id: string) => {
    setBusy("insights");
    try {
      const got = await makeInsights(id);
      if (got.failed && space.current === id) setError(got.failed === "figure_check_unavailable" ? "The figures in the advice could not be checked, so it is not shown. Your own figures are not affected." : "The AI did not answer, so there is no advice yet. Your figures are not affected.");
    } catch (e) {
      if (space.current === id) setError(e instanceof Error ? e.message : String(e));
    }
    await load(id);
    if (space.current === id) setBusy(null);
  };

  const fit = async (tiles: Tile[]) => {
    const id = activeSpaceId;
    if (!id || !tiles.length) return;
    let done = 0, dead = 0;
    setError("");
    setBusy({ done, of: tiles.length });
    await pool(tiles, 3, async (t) => {
      if (space.current !== id) return;
      try {
        if ((await fitTile(id, t.id)).status === "model_unavailable") dead += 1;
      } catch { dead += 1; }
      done += 1;
      if (space.current !== id) return;
      setBusy({ done, of: tiles.length });
      await load(id);
    });
    if (space.current !== id) return;
    if (dead) setError(`${dead} of ${tiles.length} parts got no reply from the AI. Try those again in a minute.`);
    if (dead < tiles.length) await advise(id);
    else setBusy(null);
  };

  /** Take up a point, or stop following an action. Both re-read the page. */
  const change = async (job: (id: string) => Promise<unknown>) => {
    const id = activeSpaceId;
    if (!id) return;
    try {
      await job(id);
      await load(id);
    } catch (e) {
      if (space.current === id) setError(e instanceof Error ? e.message : String(e));
    }
  };

  const ask = async (e: FormEvent) => {
    e.preventDefault();
    const [id, q] = [activeSpaceId, question.trim()];
    if (!id || !q || answer?.state === "waiting") return;
    const started = Date.now();
    setAnswer({ state: "waiting", text: "", started });
    const got = await askLive(q, id, started);
    if (space.current === id) setAnswer(got);
  };

  const connect = () => { setProductMode("graphite"); navigate("/studio#connector"); };

  if (!activeSpaceId) {
    return <Shell><Notice title="Pick a Space first" body="Choose a company's data from the Space list at the top. This page then fits itself to that data." /></Shell>;
  }
  if (!view) {
    return <Shell>{error ? <Notice title="This page did not load" body={error}><button className="biz-main mt-4" onClick={() => void load(activeSpaceId)}>Try again</button></Notice> : <p className="text-[var(--biz-soft)]" role="status">Reading {activeSpace?.name ?? "your data"}</p>}</Shell>;
  }

  const template = view.template;
  const about = ABOUT[template?.id ?? "trading"] ?? ABOUT.trading;
  const groups = GROUPS.filter(([id]) => id === "all" || view.tiles.some((t) => t.group === id));
  const other = template?.options.filter((o) => o.id !== template.id) ?? [];
  const swap = other.length && template ? (
    <p className="mt-4 max-w-prose text-sm text-[var(--biz-soft)]">
      This page is for a {template.title.toLowerCase()}{template.chosen_by === "data" ? ", chosen from what your tables hold" : ""}.{" "}
      {other.map((o) => (
        <button key={o.id} className="biz-link" disabled={!!busy} onClick={() => { setGroup("all"); void change((id) => chooseTemplate(id, o.id)); }}>Show the page for a {o.title.toLowerCase()}</button>
      ))}
    </p>
  ) : null;
  const by = new Map(view.tiles.map((t) => [t.id, t]));
  const todo = view.tiles.filter(needsFit);
  const fresh = todo.length === view.tiles.length;
  const missing = view.tiles.filter((t) => t.status === "missing");
  const unwritten = view.tiles.filter((t) => t.status === "misfit" || needsFit(t));
  const actions = view.actions ?? [];
  const take = ({ headline, taken }: Point, className: string) => taken
    ? <span className="font-semibold">You are on this</span>
    : <button className={className} onClick={() => void change((id) => followPoint(id, headline))}>I'm doing this</button>;
  const cur = currencyOf(view.tiles);
  const figures = kpis(view.tiles);
  const [lead, ...rest] = view.insights?.points ?? [];
  const go = (tile: string) => {
    setGroup("all");
    requestAnimationFrame(() => document.getElementById(`tile-${tile}`)?.scrollIntoView({ behavior: "smooth", block: "center" }));
  };
  const progress = busy && busy !== "insights" ? `Fitting your data, ${busy.done} of ${busy.of} done` : busy ? "Working out what matters most" : "";

  if (fresh && !busy) {
    return (
      <Shell>
        <Notice
          title={view.tables ? `See ${activeSpace?.name ?? "this business"} on one page` : "This Space has no data yet"}
          body={
            view.tables
              ? `${about.holds} The AI reads your ${view.tables} tables once, finds what each part needs and keeps it. After that the page opens at once and uses no AI. This takes a few minutes.`
              : "Upload a spreadsheet or connect a database, then come back here."
          }
        >
          {error ? <p className="mt-3 text-[var(--biz-bad)]">{error}</p> : null}
          <button className="biz-main mt-5" onClick={() => (view.tables ? void fit(view.tiles) : connect())}>
            {view.tables ? "Fit to my data" : "Connect data"}
          </button>
          {view.tables ? swap : null}
        </Notice>
      </Shell>
    );
  }

  const shown = view.tiles.filter(
    (t) => (group === "all" || t.group === group) && (t.status === "ok" || t.status === "empty")
      && (t.status === "empty" || !PLACED.includes(t.id)),
  );
  const sales = by.get("sales_by_month");
  const profit = by.get("profit_by_month");
  const showSales = sales?.status === "ok" && (group === "all" || group === "sales");

  return (
    <Shell>
      <section aria-label="What needs you this week">
        {lead ? (
          <div className="grid gap-6 lg:grid-cols-[1.25fr_1fr] lg:gap-10">
            <div>
              <h1 className="max-w-[20ch] text-[2rem] leading-[1.08] font-bold tracking-[-0.02em] text-balance lg:text-[3.1rem]">{lead.headline}</h1>
              <p className="mt-4 max-w-prose text-[17px] leading-relaxed">{lead.because}</p>
              <p className="mt-3 max-w-prose text-[17px] leading-relaxed"><span className="font-semibold">Do this week: </span>{lead.do_next}</p>
              <p className="mt-5 flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
                {take(lead, "biz-main")}
                <button className="biz-link" onClick={() => go(lead.tile)}>See the figures</button>
                <button className="biz-link" disabled={!!busy} onClick={() => void advise(activeSpaceId)}>{busy === "insights" ? "Reading your figures" : "Look again"}</button>
              </p>
            </div>
            <ul className="grid gap-2 self-start">
              {rest.map((p) => (
                <li key={p.headline} className={`${TONE[p.tone]} px-4 py-3`}>
                  <p className="font-semibold">{p.headline}</p>
                  <p className="mt-1 text-[15px] leading-snug">{p.do_next}</p>
                  <p className="mt-1 flex flex-wrap items-center gap-x-5 text-sm">
                    {take(p, "biz-link")}
                    <button className="biz-link" onClick={() => go(p.tile)}>See the figures</button>
                  </p>
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <div>
            <h1 className="text-[2rem] font-bold tracking-[-0.02em]">{activeSpace?.name}</h1>
            {!busy && view.tiles.some((t) => t.status === "ok") ? <button className="biz-main mt-4" onClick={() => void advise(activeSpaceId)}>Tell me what matters</button> : null}
          </div>
        )}
      </section>

      {actions.length ? (
        <section className="biz-sheet mt-8">
          <h2 className="text-lg font-bold">What you are working on</h2>
          <ul className="mt-2 divide-y divide-[var(--biz-rule)]">
            {actions.map((a) => (
              <li key={a.id} data-testid="biz-action" className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 py-3">
                <span className="min-w-0 max-w-prose"><span className="font-semibold">{a.do_next}</span> <span className="text-[var(--biz-soft)]">{outcome(a, by.get(a.tile), cur)}</span></span>
                <button className="biz-link shrink-0 text-sm" onClick={() => void change((id) => stopFollowing(id, a.id))}>Stop following</button>
              </li>
            ))}
          </ul>
          <p className="mt-2 text-sm text-[var(--biz-soft)]">Figures update when your data does. A change after you acted is a sign, not proof that the step caused it.</p>
        </section>
      ) : null}

      {progress ? <p className="mt-6 font-semibold" role="status">{progress}</p> : null}
      {error ? <p className="mt-6 text-[var(--biz-bad)]" role="alert">{error}</p> : null}

      {figures.length ? (
        <dl className="mt-8 grid grid-cols-2 gap-px bg-[var(--biz-rule)] lg:auto-cols-fr lg:grid-flow-col lg:grid-cols-none [&>*:last-child:nth-child(odd)]:col-span-2 lg:[&>*:last-child:nth-child(odd)]:col-span-1">
          {figures.map((k) => (
            <div key={k.id} className="biz-sheet !p-4">
              <dt className="text-sm text-[var(--biz-soft)]">{k.label}</dt>
              <dd className="mt-1 text-2xl font-bold tracking-tight lg:text-[1.75rem]">{k.value}</dd>
              <dd className={`text-sm ${k.bad ? "text-[var(--biz-bad)]" : "text-[var(--biz-soft)]"}`}>{k.note}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      <form onSubmit={ask} className="biz-sheet mt-4">
        <label htmlFor="biz-ask" className="font-semibold">Ask anything about this business</label>
        <div className="mt-2 flex gap-2">
          <input id="biz-ask" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder={about.ask} className="min-w-0 flex-1 border border-[var(--biz-soft)] bg-transparent px-3 py-2" autoComplete="off" />
          <button className="biz-main shrink-0" disabled={!question.trim() || answer?.state === "waiting"}>Ask</button>
        </div>
        {answer ? <div className="mt-4"><AnswerBlock side={answer} waiting="Looking through your data" /></div> : null}
      </form>

      <div className="-mx-4 mt-8 flex gap-1 overflow-x-auto px-4 lg:mx-0 lg:px-0" role="group" aria-label="Part of the business">
        {groups.map(([id, name]) => (
          <button key={id} aria-pressed={group === id} onClick={() => setGroup(id)}
            className={`shrink-0 rounded-full px-4 py-2 text-sm font-semibold ${group === id ? "bg-[var(--biz-ink)] text-[var(--biz-sheet)]" : "text-[var(--biz-soft)] hover:text-[var(--biz-ink)]"}`}>
            {name}
          </button>
        ))}
      </div>

      <div className="mt-3 grid grid-flow-row-dense gap-4 lg:grid-cols-6">
        {showSales ? (
          <TileCard tile={sales} className="lg:col-span-6" title={profit?.status === "ok" ? "Sales and gross profit by month" : sales.title}>
            <SeriesChart sales={sales} profit={profit?.status === "ok" ? profit : undefined} currency={cur} />
          </TileCard>
        ) : null}
        {shown.map((t) => (
          <TileCard key={t.id} tile={t} title={t.title} className={span(t)}>
            {t.status === "empty" ? <p className="text-[var(--biz-soft)]">The query ran and found no rows.</p>
              : t.kind === "series" ? <SeriesChart sales={t} currency={cur} noun={NOUN[t.id] ?? t.title} />
              : t.kind === "rank" ? <RankBars tile={t} currency={cur} />
              : <RowsTable tile={t} currency={cur} phone={!isLg} />}
          </TileCard>
        ))}
      </div>

      {unwritten.length && !busy ? (
        <section className="mt-10">
          <h2 className="text-xl font-bold">Not ready yet</h2>
          <p className="mt-2 max-w-prose text-[var(--biz-soft)]">The AI did not get a checked query for {unwritten.map((t) => t.title.toLowerCase()).join(", ")}. Your data may well hold this.</p>
          <button className="biz-main mt-4" onClick={() => void fit(unwritten)}>Try again</button>
        </section>
      ) : null}
      {missing.length && !busy ? (
        <section className="mt-10">
          <h2 className="text-xl font-bold">Connect these to see more</h2>
          <ul className="mt-3 grid gap-x-8 gap-y-2 lg:grid-cols-2">
            {missing.map((t) => (
              <li key={t.id} className="border-t border-[var(--biz-rule)] pt-2">
                <span className="font-semibold">{t.title}</span>
                <span className="text-[var(--biz-soft)]"> needs {t.needs}. </span>
                <button className="biz-link" onClick={() => void fit([t])}>Try again</button>
              </li>
            ))}
          </ul>
          <button className="biz-main mt-5" onClick={connect}>Connect data</button>
        </section>
      ) : null}
      <p className="mt-10 max-w-prose text-sm text-[var(--biz-soft)]">
        Every figure is read from your own tables each time this page opens. <Link className="biz-link" to="/context">See what the AI knows about them</Link>
      </p>
      {swap}
    </Shell>
  );
}

function Shell({ children }: { children: ReactNode }) {
  return <div className="biz h-full overflow-y-auto"><div className="mx-auto max-w-6xl px-4 py-7 lg:px-10 lg:py-12">{children}</div></div>;
}
function Notice({ title, body, children }: { title: string; body: string; children?: ReactNode }) {
  return <div className="max-w-xl"><h1 className="text-[2rem] leading-tight font-bold tracking-[-0.02em] lg:text-[2.75rem]">{title}</h1><p className="mt-3 text-[17px] leading-relaxed">{body}</p>{children}</div>;
}
function TileCard({ tile, title, className, children }: { tile: Tile; title: string; className: string; children: ReactNode }) {
  return (
    <section id={`tile-${tile.id}`} data-testid="biz-tile" className={`biz-sheet flex min-w-0 flex-col ${className}`}>
      <h2 className="mb-4 text-lg font-bold">{title}</h2>
      <div className="flex-1">{children}</div>
      <details className="mt-4 text-sm">
        <summary className="biz-link cursor-pointer">How this is worked out</summary>
        <p className="mt-2 text-[var(--biz-soft)]">{tile.question}</p>
        {tile.sql ? <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-words bg-[var(--biz-ground)] p-3 text-[13px]">{tile.sql}</pre> : null}
      </details>
    </section>
  );
}
