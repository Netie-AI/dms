import { useCallback, useEffect, useRef, useState } from "react";
import { slideEvents, slidesSay, type DeckEvent } from "@/lib/slidesStream";
import { useModalFocus } from "@/lib/useModalFocus";
import { StepGlyph } from "./glyphs";
import "./slides.css";

export type SlideSeed = { question: string; text: string; sql: string };
type Doing = "reading" | "drawing" | "improving" | "changing" | null;

const LOOKS: [string, string, string, string][] = [
  ["clean", "Clean", "#ffffff", "#12a184"],
  ["consulting", "Consulting", "#f4f6f8", "#123a63"],
  ["editorial", "Editorial", "#f7f2ea", "#b4472e"],
  ["swiss", "Swiss", "#ffffff", "#e1251b"],
  ["dark", "Dark", "#101614", "#35d0a5"],
];
const TRY = ["Make it shorter", "Write it in Chinese", "For the bank", "Add what to do next"];
const DOING: Record<Exclude<Doing, null>, string> = {
  reading: "Reading the figures again",
  drawing: "Drawing the slides",
  improving: "The AI is improving the design. You can use the slides now",
  changing: "Changing the slides",
};

/** SLIDES-STUDIO-01: from answers to finished slides, on one sheet beside the chat. */
export function SlidesStudio({
  spaceId,
  seeds,
  business,
  onClose,
}: {
  spaceId: string;
  seeds: SlideSeed[];
  business: boolean;
  onClose: () => void;
}) {
  const sheet = useRef<HTMLElement | null>(null);
  const work = useRef<AbortController | null>(null);
  const [deck, setDeck] = useState<DeckEvent | null>(null);
  const [slides, setSlides] = useState<(string | null)[]>([]);
  const [at, setAt] = useState(0);
  const [way, setWay] = useState<"next" | "prev">("next");
  const [doing, setDoing] = useState<Doing>("reading");
  const [note, setNote] = useState("");
  const [text, setText] = useState("");
  const [saving, setSaving] = useState("");
  const [present, setPresent] = useState(false);
  const deckRef = useRef<DeckEvent | null>(null);
  const count = slides.length;

  const run = useCallback(async (path: string, body: unknown, as: Exclude<Doing, null>): Promise<boolean> => {
    work.current?.abort();
    const mine = new AbortController();
    work.current = mine;
    setDoing(as);
    setNote("");
    let good = true;
    try {
      for await (const e of slideEvents(path, body, mine.signal)) {
        if (e.type === "figures") {
          setDoing("drawing");
          if (e.left_out.length) setNote(`Left out, because the query could not be read again: ${e.left_out.join(", ")}`);
        } else if (e.type === "deck") {
          deckRef.current = e;
          setDeck(e);
          setSlides((old) => e.titles.map((_, i) => old[i] ?? null));
          setAt((i) => Math.min(i, Math.max(0, e.titles.length - 1)));
        } else if (e.type === "slide") {
          setSlides((old) => old.map((s, i) => (i === e.n ? e.src : s)));
        } else if (e.type === "kept" || e.type === "failed") {
          good = false;
          setNote(slidesSay(e.code));
        }
      }
    } catch {
      if (mine.signal.aborted) return false;
      good = false;
      setNote("The connection stopped. Try again.");
    }
    if (work.current === mine) setDoing(null);
    return good;
  }, []);

  useEffect(() => {
    let live = true;
    void (async () => {
      const ok = await run("/api/v1/slides", { space_id: spaceId, answers: seeds, business }, "reading");
      if (ok && live && deckRef.current) await run(`/api/v1/slides/${deckRef.current.run_id}/change`, { ask: "" }, "improving");
    })();
    return () => {
      live = false;
      work.current?.abort();
    };
    // Once for each opening of the sheet: what the chat adds later does not start it again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const go = useCallback((to: number) => {
    setAt((now) => {
      const next = Math.max(0, Math.min(to, count - 1));
      if (next !== now) setWay(next > now ? "next" : "prev");
      return next;
    });
  }, [count]);
  const close = useCallback(() => (present ? setPresent(false) : onClose()), [present, onClose]);
  useModalFocus(true, sheet, close, '[data-testid="step-slides"]');

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).matches("input, textarea")) return;
      if (e.key === "ArrowRight" || e.key === "PageDown") go(at + 1);
      if (e.key === "ArrowLeft" || e.key === "PageUp") go(at - 1);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [at, go]);

  const change = (body: { ask?: string; look?: string; undo?: boolean }) => {
    if (!deck) return;
    void run(`/api/v1/slides/${deck.run_id}/change`, body, "changing").then((ok) => ok && body.ask && setText(""));
  };

  async function save(fmt: "pptx" | "pdf") {
    if (!deck) return;
    setSaving(fmt);
    try {
      const res = await fetch(`/api/v1/slides/${deck.run_id}/file/${fmt}`);
      if (!res.ok) throw new Error();
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? `Slides.${fmt}`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch {
      setNote("The file could not be made. Try again in a minute.");
    } finally {
      setSaving("");
    }
  }

  const touch = useRef(0);
  const swipe = {
    onTouchStart: (e: React.TouchEvent) => { touch.current = e.touches[0].clientX; },
    onTouchEnd: (e: React.TouchEvent) => {
      const by = e.changedTouches[0].clientX - touch.current;
      if (Math.abs(by) > 45) go(at + (by < 0 ? 1 : -1));
    },
  };
  const busy = doing === "reading" || doing === "drawing" || doing === "changing";
  const src = slides[at] ?? null;
  const picture = src ? (
    <img key={`${at}-${src.length}`} className={`shot shot--${way}`} src={src} alt={deck?.titles[at] || `Slide ${at + 1}`} draggable={false} />
  ) : (
    <div className="shot shot--wait" aria-hidden="true"><i /><i /><i /></div>
  );

  return (
    <>
      <div className="deck__shade" aria-hidden="true" onClick={onClose} />
      <section ref={sheet} className="deck" role="dialog" aria-modal="true" aria-label="Slides" data-testid="slides-studio">
        <header className="deck__top">
          <div className="deck__name">
            <b>{deck?.title || "Your slides"}</b>
            <span role="status">{doing ? DOING[doing] : count ? `${count} slides, every figure from your data` : ""}{doing && <i className="dots" aria-hidden="true"><i /><i /><i /></i>}</span>
          </div>
          <button type="button" className="step" disabled={!count} onClick={() => setPresent(true)}><StepGlyph name="play" /> Present</button>
          <button type="button" className="step step--main" disabled={!count || saving !== ""} onClick={() => void save("pptx")} data-testid="slides-pptx"><StepGlyph name="down" /> {saving === "pptx" ? "Making it" : "PowerPoint"}</button>
          <button type="button" className="step" disabled={!count || saving !== ""} onClick={() => void save("pdf")}>{saving === "pdf" ? "Making it" : "PDF"}</button>
          <button type="button" className="step step--icon" aria-label="Close" onClick={onClose}><StepGlyph name="close" /></button>
        </header>
        <div className="deck__bar" data-on={doing !== null} aria-hidden="true" />
        <div className="deck__body">
          <div className="stage" {...swipe}>
            {picture}
            {count > 1 && <button type="button" className="stage__go stage__go--prev" aria-label="Slide before" disabled={at === 0} onClick={() => go(at - 1)}><StepGlyph name="prev" /></button>}
            {count > 1 && <button type="button" className="stage__go stage__go--next" aria-label="Next slide" disabled={at === count - 1} onClick={() => go(at + 1)}><StepGlyph name="next" /></button>}
          </div>
          <ol className="reel" aria-label="All slides">
            {(count ? slides : [null, null, null, null]).map((s, i) => (
              <li key={i} style={{ animationDelay: `${Math.min(i, 12) * 45}ms` }}>
                <button type="button" aria-label={`Slide ${i + 1}: ${deck?.titles[i] ?? ""}`} aria-current={i === at} disabled={!count} onClick={() => go(i)}>
                  {s ? <img src={s} alt="" draggable={false} /> : <span className="shot--wait" />}
                </button>
              </li>
            ))}
          </ol>
          {note && <p className="deck__note" role="status">{note}</p>}
          <div className="looks" role="group" aria-label="Look">
            {LOOKS.map(([id, name, paper, ink]) => (
              <button key={id} type="button" className="look" aria-pressed={deck?.look === id} disabled={!count || busy} onClick={() => change({ look: id })}>
                <i style={{ background: `linear-gradient(135deg, ${paper} 55%, ${ink} 56%)` }} /> {name}
              </button>
            ))}
          </div>
        </div>
        <footer className="deck__foot">
          <div className="steps__row">
            {TRY.map((t) => <button key={t} type="button" className="step step--ask" disabled={!count || busy} onClick={() => change({ ask: t })}>{t}</button>)}
            <button type="button" className="step step--ask" disabled={!deck || deck.version < 2 || busy} onClick={() => change({ undo: true })}><StepGlyph name="back" /> Undo</button>
          </div>
          <form className="deck__ask" onSubmit={(e) => { e.preventDefault(); if (text.trim()) change({ ask: text.trim() }); }}>
            <input value={text} maxLength={400} onChange={(e) => setText(e.target.value)} disabled={!count} aria-label="Change the slides" placeholder="Change anything, for example: start with the money owed" />
            <button type="submit" className="step step--main step--icon" aria-label="Change the slides" disabled={!text.trim() || busy}><StepGlyph name="send" /></button>
          </form>
        </footer>
        {present && (
          <Present at={at} count={count} onGo={go} onEnd={() => setPresent(false)} swipe={swipe}>{picture}</Present>
        )}
      </section>
    </>
  );
}

function Present({ at, count, onGo, onEnd, swipe, children }: {
  at: number;
  count: number;
  onGo: (n: number) => void;
  onEnd: () => void;
  swipe: object;
  children: React.ReactNode;
}) {
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = box.current;
    el?.focus();
    // A phone browser may refuse full screen. The page is covered either way.
    void el?.requestFullscreen?.().catch(() => undefined);
    const left = () => { if (!document.fullscreenElement) onEnd(); };
    document.addEventListener("fullscreenchange", left);
    return () => {
      document.removeEventListener("fullscreenchange", left);
      if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <div ref={box} className="present" tabIndex={-1} role="group" aria-label={`Presenting, slide ${at + 1} of ${count}`} {...swipe}
      onClick={() => (at < count - 1 ? onGo(at + 1) : onEnd())}>
      {children}
      <span className="present__n">{at + 1} / {count}</span>
      <button type="button" className="present__x" aria-label="Stop presenting" onClick={(e) => { e.stopPropagation(); onEnd(); }}><StepGlyph name="close" /></button>
    </div>
  );
}
