import { useMemo } from "react";
import { useApp } from "@/context/AppContext";
import { useFeature } from "@/lib/features";
import { crewLink, crewUrl, followUps } from "@/lib/nextSteps";
import { downloadDocx } from "@/lib/officeExport";
import type { AnswerEnvelope } from "@/lib/types";
import { StepGlyph } from "./glyphs";
import "./slides.css";

/** NEXT-STEPS-01: under the newest answer, what to make of it and what to ask next. */
export function NextSteps({
  question,
  envelope,
  offered,
  onSlides,
}: {
  question: string;
  envelope: AnswerEnvelope;
  offered: string[];
  onSlides: () => void;
}) {
  const { ask, asking } = useApp();
  const slides = useFeature("slides");
  const crew = crewUrl();
  const asks = useMemo(
    () => [...new Set([...offered, ...followUps(question, envelope)])].slice(0, 4),
    [offered, question, envelope],
  );
  return (
    <section className="steps" aria-label="What to do next" data-testid="next-steps">
      <div className="steps__row">
        {slides && (
          <button type="button" className="step step--main" onClick={onSlides} data-testid="step-slides">
            <StepGlyph name="slides" /> Create slides
          </button>
        )}
        <button type="button" className="step" onClick={() => downloadDocx(envelope)}>
          <StepGlyph name="report" /> Word report
        </button>
        {crew && (
          <a className="step" href={crewLink(crew, question, envelope)} target="_blank" rel="noreferrer">
            <StepGlyph name="people" /> Give it to Crew
          </a>
        )}
      </div>
      {asks.length > 0 && (
        <div className="steps__row" data-testid="continue-chips">
          {asks.map((q) => (
            <button key={q} type="button" className="step step--ask" disabled={asking} onClick={() => void ask(q)}>
              <StepGlyph name="ask" /> {q}
            </button>
          ))}
        </div>
      )}
    </section>
  );
}
