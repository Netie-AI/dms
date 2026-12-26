import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { StepGlyph } from "./glyphs";

/** The + beside the question box: what can be made or added from here. */
export function ComposerMenu({
  slides,
  answers,
  business,
  onSlides,
  onReview,
  onNew,
}: {
  slides: boolean;
  answers: number;
  business: boolean;
  onSlides: () => void;
  onReview: () => void;
  onNew?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  const navigate = useNavigate();
  useEffect(() => {
    if (!open) return;
    box.current?.querySelector<HTMLButtonElement>(".plus__menu button:not(:disabled)")?.focus();
    const away = (e: PointerEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent) {
        if (e.key !== "Escape") return;
        box.current?.querySelector<HTMLButtonElement>("button")?.focus();
      } else if (box.current?.contains(e.target as Node)) return;
      setOpen(false);
    };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", away);
    return () => {
      window.removeEventListener("pointerdown", away);
      window.removeEventListener("keydown", away);
    };
  }, [open]);
  const pick = (what: () => void) => () => { setOpen(false); what(); };
  return (
    <div ref={box} className="plus">
      <button type="button" className="step step--icon" aria-label="Add or make something" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)} data-testid="composer-plus">
        <StepGlyph name="plus" />
      </button>
      {open && (
        <div className="plus__menu" role="menu">
          {slides && (
            <button type="button" role="menuitem" disabled={!answers} onClick={pick(onSlides)}>
              <StepGlyph name="slides" /><span>Create slides<small>{answers ? `From the ${answers === 1 ? "answer" : `${answers} answers`} in this chat` : "Ask a question first"}</small></span>
            </button>
          )}
          {slides && business && (
            <button type="button" role="menuitem" onClick={pick(onReview)}>
              <StepGlyph name="chart" /><span>Business review deck<small>Sales, money owed, stock, suppliers, deals</small></span>
            </button>
          )}
          <button type="button" role="menuitem" onClick={pick(() => navigate("/studio"))}>
            <StepGlyph name="upload" /><span>Upload Excel or CSV</span>
          </button>
          <button type="button" role="menuitem" onClick={pick(() => navigate("/studio#connector"))}>
            <StepGlyph name="data" /><span>Connect a database<small>MySQL, PostgreSQL, SQL Server</small></span>
          </button>
          {onNew && (
            <button type="button" role="menuitem" onClick={pick(onNew)}>
              <StepGlyph name="plus" /><span>New chat</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}
