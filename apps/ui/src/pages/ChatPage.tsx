import { useCallback, useEffect, useRef, useState } from "react";
import type { AnswerEnvelope } from "@/lib/types";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { AnswerMessage } from "@/components/AnswerMessage";
import { CreatePanel, type CreateKind } from "@/components/CreatePanel";
import { InstallHint } from "@/components/InstallHint";
import { ComposerMenu } from "@/components/slides/ComposerMenu";
import { StepGlyph } from "@/components/slides/glyphs";
import { NextSteps } from "@/components/slides/NextSteps";
import { SlidesStudio, type SlideSeed } from "@/components/slides/SlidesStudio";
import { isAbstain, readAccess, readClarify } from "@/components/studio/abstainReason";
import { ResultView } from "@/components/studio/ResultView";
import { ScopeChip } from "@/components/ScopeChip";
import { seedsFromMessages } from "@/components/studio/CreateDocsPanel";
import { SourcesOpenButton } from "@/components/SourcePanel";
import { useApp, useSourcePanelOpen, type ChatMessage } from "@/context/AppContext";
import { fetchContextMap } from "@/lib/contextLens";
import { useFeature } from "@/lib/features";
import { askInstead, pickFailed, starters, type Starter } from "@/lib/nextSteps";
import { useIsLg, useIsNarrowPhone } from "@/lib/viewport";
import "@/components/slides/slides.css";

function askedBefore(messages: ChatMessage[], index: number): string {
  for (let i = index - 1; i >= 0; i -= 1) {
    const item = messages[i];
    if (item.role === "user") return item.text;
  }
  return "";
}

/** NO-DEAD-END-01: every question this chat already asked and was refused. */
function refusedBefore(messages: ChatMessage[]): string[] {
  return messages.flatMap((m, i) => (m.role === "assistant" && isAbstain(m.envelope) ? [askedBefore(messages, i)] : []));
}

/** The answers of this chat that a deck can be made of: a figure was given and its query is known. */
function slideSeeds(messages: ChatMessage[], space: string | null): SlideSeed[] {
  return messages
    .map((m, i) => (m.role === "assistant" && !isAbstain(m.envelope) && m.envelope.sql_used && (m.envelope.space_id ?? space) === space
      ? { question: askedBefore(messages, i), text: m.envelope.text, sql: m.envelope.sql_used }
      : null))
    .filter((x): x is SlideSeed => x !== null)
    .slice(-12);
}

/** NO-DEAD-END-01: under a refusal, questions this Space can answer. Nothing when there are none. */
function AskInstead({ questions, onAsk }: { questions: string[]; onAsk: (q: string) => void }) {
  if (!questions.length) return null;
  return (
    <section className="steps steps--stack" aria-labelledby="ask-instead-lead" data-testid="ask-instead">
      <p id="ask-instead-lead" className="text-sm text-[var(--color-ink-muted)]">You can ask:</p>
      <div className="steps__row">
        {questions.map((q) => (
          <button key={q} type="button" className="step step--ask" onClick={() => onAsk(q)}>
            <StepGlyph name="ask" /> {q}
          </button>
        ))}
      </div>
    </section>
  );
}

export function ChatPage() {
  const {
    messages,
    ask,
    askError,
    asking,
    askStages,
    cancelAsk,
    clearThread,
    activeSpace,
    askMode,
    spacesFromApi,
    suggestions,
    sessionId,
    latestAnswer,
    cortexContractOk,
    cortexContractRoutesOk,
    cortexTrustOk,
    askQueueDepth,
    composerPaused,
    composerPauseReason,
    groundedTables,
    groundedLabels,
    setGrounded,
    productMode,
  } = useApp();
  const isLg = useIsLg();
  const narrow = useIsNarrowPhone();
  const sourcePanelOpen = useSourcePanelOpen();
  const location = useLocation();
  const navigate = useNavigate();
  const [draft, setDraft] = useState("");
  const [createKind, setCreateKind] = useState<CreateKind | null>(null);
  const [studio, setStudio] = useState<{ seeds: SlideSeed[]; business: boolean } | null>(null);
  const [starts, setStarts] = useState<Starter[]>([]);
  const slidesOn = useFeature("slides");
  const mapOn = useFeature("context_lens");
  const businessOn = useFeature("business_view");
  const nextOn = useFeature("next_after_refusal");
  // NO-DEAD-END-01: a pick on the last card shows its answer in place; the line follows that answer.
  const [picked, setPicked] = useState<{ id: string; envelope: AnswerEnvelope } | null>(null);
  const lastId = messages.length ? messages[messages.length - 1].id : "";
  const shownAnswer = picked && picked.id === lastId ? picked.envelope : latestAnswer;
  const spaceId = activeSpace?.id ?? null;
  const seeds = slideSeeds(messages, spaceId);
  const makeSlides = (business = false) => {
    if (spaceId) setStudio({ seeds: business ? [] : seeds, business });
  };
  // What a new chat offers comes from the tables of this Space, so it is never a question they cannot answer.
  useEffect(() => {
    setStarts([]);
    if (!(mapOn || nextOn) || !spaceId) return;
    const ctrl = new AbortController();
    fetchContextMap(spaceId, ctrl.signal).then((m) => setStarts(starters(m.tables))).catch(() => undefined);
    return () => ctrl.abort();
  }, [mapOn, nextOn, spaceId]);
  const closeCreate = useCallback(() => setCreateKind(null), []);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);

  // One line until the text needs more, capped at about five. On a phone, text of more than one line
  // takes the whole width, with the buttons under it.
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const fitComposer = useCallback((el: HTMLTextAreaElement, text: string) => {
    el.style.height = "";
    el.form?.classList.remove("box--tall");
    // Empty: stay one line even when the placeholder is wider than the field.
    if (!text) return;
    if (el.scrollHeight > el.clientHeight + 1) el.form?.classList.add("box--tall");
    el.style.height = `${Math.min(el.scrollHeight + 2, 148)}px`;
  }, []);
  useEffect(() => {
    const el = composerRef.current;
    if (el) fitComposer(el, draft);
  }, [draft, isLg, asking, fitComposer]); // `asking` swaps the placeholder, which can wrap
  // A rotation changes the width without changing the draft: the same text wraps to a different
  // number of lines, so the height measured for the old width is wrong (clipped, or too tall).
  useEffect(() => {
    const el = composerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let width = el.clientWidth;
    let raf = 0;
    const ro = new ResizeObserver(() => {
      if (el.clientWidth === width) return; // our own height change is not a reason to measure again
      width = el.clientWidth;
      // Next frame: changing the observed element's height inside its own callback raises
      // "ResizeObserver loop completed with undelivered notifications" on the window.
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => fitComposer(el, draftRef.current));
    });
    ro.observe(el);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
    };
  }, [isLg, fitComposer]);

  useEffect(() => {
    // A finished answer is read from its top (badge, then the figure).
    // Scrolling to its end put both above the screen on every ask.
    const last = messages[messages.length - 1];
    if (!asking && last?.role === "assistant") {
      const answers = scrollRef.current?.querySelectorAll('[data-testid="answer-message"]');
      answers?.[answers.length - 1]?.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, askError, asking, askQueueDepth]);

  // Studio hands the selection / buyer-walk question through router state.
  // Consume it once and clear it, so a later back-navigation does not silently
  // re-apply a scope or draft the user has since cleared.
  useEffect(() => {
    const s = location.state as
      | {
          groundedTables?: string[];
          groundedLabels?: string[];
          draftQuestion?: string;
          deliverable?: CreateKind;
        }
      | null;
    let consumed = false;
    if (s?.groundedTables?.length) {
      setGrounded(s.groundedTables, s.groundedLabels ?? []);
      consumed = true;
    }
    const draftQuestion = s?.draftQuestion?.trim();
    if (draftQuestion) {
      setDraft(draftQuestion);
      consumed = true;
    }
    if (s?.deliverable) {
      setCreateKind(s.deliverable);
      consumed = true;
    }
    if (consumed) {
      navigate(location.pathname, { replace: true, state: null });
    }
  }, [location, navigate, setGrounded]);

  const submit = (q: string) => {
    const trimmed = q.trim();
    if (!trimmed) return;
    setDraft("");
    void ask(trimmed);
  };

  // "+ New, Create slides" opens the studio where this deployment has it, else the old panel.
  const showSlides = createKind === "slides" && slidesOn && seeds.length > 0 && spaceId !== null;
  useEffect(() => {
    if (!showSlides) return;
    setCreateKind(null);
    setStudio({ seeds, business: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showSlides]);

  const empty = messages.length === 0 && !askError;
  const chatWidth = productMode === "cream" ? "max-w-3xl" : "max-w-2xl";

  return (
    <div className="relative flex h-full min-h-0 flex-col">
      {groundedTables.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 border-b border-[var(--color-accent)]/40 bg-[var(--color-accent)]/5 px-6 py-2 text-xs max-lg:px-4">
          <span className="font-medium text-[var(--color-ink)]">
            Grounded in {groundedTables.length}{" "}
            {groundedTables.length === 1 ? "file" : "files"}
          </span>
          <span className="text-[var(--color-ink-muted)]">
            {(groundedLabels.length ? groundedLabels : groundedTables).join(", ")}
          </span>
          <span className="text-[var(--color-ink-muted)]">
            Anything outside this is refused.
          </span>
          <button
            type="button"
            onClick={() => setGrounded([], [])}
            className="ml-auto text-[var(--color-accent)] hover:underline"
          >
            Use the whole Space
          </button>
        </div>
      )}
      <div
        ref={scrollRef}
        data-testid="chat-scroll"
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-6 py-6 max-lg:px-4 max-lg:py-4"
      >
        {empty ? (
          <div className={`hello mx-auto ${chatWidth}`}>
            <h1 className="font-[family-name:var(--font-display)] text-3xl font-semibold tracking-tight text-[var(--color-ink)]">
              {productMode === "cream" ? "Ask your company's data" : "Ask about your data"}
            </h1>
            <p className="mt-2 text-[var(--color-ink-muted)]">
              {activeSpace
                ? `Scoped to ${activeSpace.name}. Every number is a button back to its cell.`
                : "Company-wide data. Pick a Space in the top bar to narrow what a question can see."}
            </p>
            <InstallHint />
            {productMode === "cream" && starts.length === 0 && (
              <p className="mt-2 text-sm text-[var(--color-ink-muted)] max-lg:hidden">
                If we cannot stand behind a figure, we say so. Open Library, pick a
                table, Ask about this table. Share the CSV from any answer.
                Operate mode in the top bar opens Studio, ontology, and the ledger.
              </p>
            )}
            {askMode === "demo" && (
              <p className="mt-3 border border-[var(--color-warn)]/40 bg-[var(--color-warn-soft)] px-3 py-2 text-sm text-[var(--color-warn)] max-lg:hidden">
                Demo ask mode — answers compute from the local DuckDB warehouse. Not certified.
                {spacesFromApi ? " Spaces loaded from DMS API." : " Using offline Space fixtures."}
              </p>
            )}
            {askMode === "live" && cortexContractOk === false && (
              <p className="mt-3 border border-[var(--color-danger)]/40 bg-[var(--color-surface)] px-3 py-2 text-sm text-[var(--color-danger)]">
                The analysis service is not reachable. A question stays on screen and says when no
                figure can be given.
              </p>
            )}
            {askMode === "live" && cortexContractOk !== false && cortexContractRoutesOk === false && (
              <p className="mt-3 border border-[var(--color-danger)]/40 bg-[var(--color-surface)] px-3 py-2 text-sm text-[var(--color-danger)]">
                The analysis service is missing its contract routes, so a question cannot be submitted.
              </p>
            )}
            {askMode === "live" &&
              cortexContractOk !== false &&
              cortexContractRoutesOk !== false &&
              cortexTrustOk === false && (
              <p className="mt-3 border border-[var(--color-danger)]/40 bg-[var(--color-surface)] px-3 py-2 text-sm text-[var(--color-danger)]">
                Sign-in trust is not ready, so a question may not run.
              </p>
            )}
            {starts.length > 0 && (
              <ul className="starts" data-testid="starters" aria-label="Good first questions">
                {starts.map((x) => (
                  <li key={x.question}>
                    <button type="button" className="start" onClick={() => submit(x.question)}>
                      <b><StepGlyph name={x.icon} /> {x.topic}</b>
                      <span>{x.question}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {starts.length > 0 && (
              <div className="steps mt-4"><div className="steps__row">
                {slidesOn && businessOn && (
                  <button type="button" className="step step--main" onClick={() => makeSlides(true)}><StepGlyph name="slides" /> Make a business review deck</button>
                )}
                {!isLg && (
                  <Link className="step" to="/studio"><StepGlyph name="upload" /> Upload Excel or CSV</Link>
                )}
              </div></div>
            )}
            {suggestions.length > 0 && starts.length === 0 && (
              <p className="mt-8 text-[11px] font-semibold uppercase tracking-[0.14em] text-[var(--color-ink-muted)]">
                Suggested
              </p>
            )}
            <ul className="mt-3 grid gap-2 sm:grid-cols-2">
              {(starts.length ? [] : suggestions).map((q) => (
                <li key={q}>
                  <button
                    type="button"
                    onClick={() => submit(q)}
                    className="h-full w-full border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-3 py-3 text-left text-sm leading-snug text-[var(--color-ink)] transition hover:border-[var(--color-accent)] hover:bg-[var(--color-accent-soft)]/30"
                  >
                    {q}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <div className={`mx-auto ${chatWidth} space-y-4`}>
            <div className="flex items-center justify-between gap-3">
              <p className="truncate text-xs text-[var(--color-ink-muted)]">
                {/* The id is for support on a desk; on a phone it only pushes the useful words out of the line. */}
                {[
                  isLg ? `Session ${sessionId}` : null,
                  askMode === "demo" ? "demo warehouse" : null,
                  askQueueDepth > 0 ? `queue ${askQueueDepth}` : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              <button
                type="button"
                onClick={clearThread}
                className="shrink-0 text-sm text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
              >
                New chat
              </button>
            </div>
            {askMode === "demo" && (
              <p className="border border-[var(--color-warn)]/40 bg-[var(--color-warn-soft)] px-3 py-2 text-sm text-[var(--color-warn)] max-lg:hidden">
                Demo mode — L2 badges only. Numbers come from DuckDB, not a certified Cortex path.
              </p>
            )}
            {messages.map((m, index) =>
              m.role === "user" ? (
                <div
                  key={m.id}
                  className="say"
                >
                  {m.text}
                </div>
              ) : (
                <div key={m.id} className="arrive">
                  <AnswerMessage
                    envelope={m.envelope}
                    question={askedBefore(messages, index)}
                    seeds={seedsFromMessages(messages)}
                    onFollow={(next) => setPicked({ id: m.id, envelope: next })}
                  />
                </div>
              ),
            )}
            {askError && (
              <p className="border border-[var(--color-danger)]/30 bg-[var(--color-surface)] px-3 py-2 text-sm text-[var(--color-danger)]">
                {askError}
              </p>
            )}
            {asking || askStages.length > 0 ? (
              <ResultView
                envelope={null}
                stages={askStages}
                onCancel={asking ? cancelAsk : undefined}
              />
            ) : null}
            {latestAnswer && !asking && !isAbstain(latestAnswer) && latestAnswer.plan_origin !== "ontology_plan" && (
              <NextSteps
                question={askedBefore(messages, messages.length)}
                envelope={latestAnswer}
                offered={suggestions}
                onSlides={() => {
                  const last = seeds.at(-1);
                  if (spaceId && last) setStudio({ seeds: [last], business: false });
                }}
              />
            )}
            {nextOn && shownAnswer && !asking && isAbstain(shownAnswer) && (
              <AskInstead
                questions={
                  (readClarify(shownAnswer) && !pickFailed(shownAnswer)) || readAccess(shownAnswer)
                    ? []
                    : askInstead(shownAnswer, refusedBefore(messages), starts)
                }
                onAsk={(q) => void ask(q)}
              />
            )}
            <div ref={bottomRef} />
          </div>
        )}
      </div>

      {studio && spaceId && (
        <SlidesStudio spaceId={spaceId} seeds={studio.seeds} business={studio.business} onClose={() => setStudio(null)} />
      )}
      {createKind && !showSlides && (
        <CreatePanel
          kind={createKind}
          answer={latestAnswer}
          onClose={closeCreate}
          onAsk={() => {
            setCreateKind(null);
            // After the panel has handed focus back to its opener.
            requestAnimationFrame(() => requestAnimationFrame(() => composerRef.current?.focus()));
          }}
        />
      )}
      <div className="shrink-0 border-t border-[var(--color-line)] bg-[var(--color-panel)]/80 px-4 py-3 max-lg:py-2 max-lg:short:py-1">
        <div className={`mx-auto flex ${chatWidth} flex-col gap-2`}>
          {/* Desktop: the chip spans the composer. Phone: the top bar names the Space and Sources carries the count. */}
          {(isLg || (slidesOn && spaceId && seeds.length > 1)) && (
            <div className="scope">
              {isLg && <ScopeChip />}
              {slidesOn && spaceId && seeds.length > 1 && !asking && (
                <button type="button" className="step step--main pop" onClick={() => makeSlides()} data-testid="chat-slides"><StepGlyph name="slides" /> Slides from {seeds.length} answers</button>
              )}
            </div>
          )}
          {composerPaused && composerPauseReason && (
            <p className="border border-[var(--color-warn)]/40 bg-[var(--color-warn-soft)] px-3 py-2 text-sm text-[var(--color-warn)]">
              {composerPauseReason}
            </p>
          )}
          {askQueueDepth > 0 && (
            <p className="text-[11px] text-[var(--color-ink-muted)]">
              {askQueueDepth} question{askQueueDepth === 1 ? "" : "s"} queued. It is sent after the
              current answer.
            </p>
          )}
          <form
            className="box"
            onSubmit={(e) => {
              e.preventDefault();
              if (draft.trim()) submit(draft.trim());
            }}
          >
            {/* A phone keeps the width for the question: there, these are on the new chat and under an answer. */}
            {isLg && (
              <ComposerMenu
                slides={slidesOn && spaceId !== null}
                answers={seeds.length}
                business={businessOn}
                onSlides={() => makeSlides()}
                onReview={() => makeSlides(true)}
                onNew={messages.length ? clearThread : undefined}
              />
            )}
            <textarea
              ref={composerRef}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                // An IME (pinyin, kana, hangul) confirms a candidate with Enter; that is not a send.
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  if (draft.trim()) submit(draft.trim());
                }
              }}
              placeholder={
                isLg
                  ? asking
                    ? "Type the next question. It waits its turn"
                    : "Ask about your data"
                  : asking
                    ? "Next question…"
                    : narrow
                      ? "Ask a question…"
                      : "Ask about your data…"
              }
              aria-label={isLg ? undefined : "Ask about your data"}
              enterKeyHint="send"
              rows={1}
              className="caret-[var(--color-ink)] placeholder:text-[var(--color-ink-muted)]"
            />
            {!isLg && !sourcePanelOpen && <SourcesOpenButton />}
            <button
              type="submit"
              disabled={!draft.trim()}
              className="step step--main"
            >
              {asking ? "Queue" : "Ask"}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
