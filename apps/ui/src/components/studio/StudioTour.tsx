import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useModalFocus } from "@/lib/useModalFocus";
import {
  TOUR_STEPS,
  applyTourKey,
  pickTourAnchor,
  popoverPlacement,
  prefersReducedMotion,
  prevTourIndex,
  reducedMotionQuery,
  spotlightRect,
  type TourStep,
} from "@/lib/studioGuide";
import "./studioTour.css";

type Spot = {
  step: TourStep;
  index: number;
  visible: boolean;
  hole: { top: number; left: number; width: number; height: number } | null;
  card: { top: number; left: number; side: "below" | "above" };
};

type Props = {
  open?: boolean;
  step?: number;
  onClose?: () => void;
};

const CARD = { width: 352, height: 188 };

export function StudioTour({ open = false, step = 0, onClose }: Props) {
  const [index, setIndex] = useState(step);
  const [spot, setSpot] = useState<Spot | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const reduced = prefersReducedMotion(reducedMotionQuery());
  const close = useCallback(() => onClose?.(), [onClose]);

  useEffect(() => {
    setIndex(step);
  }, [step]);

  const measure = useCallback(() => {
    const def = TOUR_STEPS[index];
    if (!def || typeof document === "undefined") {
      setSpot(null);
      return;
    }
    const picked = pickTourAnchor(def, document);
    const box = picked?.visible ? picked.el.getBoundingClientRect() : null;
    const hole = box ? spotlightRect(box) : null;
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    const card = hole
      ? popoverPlacement(hole, CARD, viewport)
      : {
          top: viewport.height - CARD.height - 24,
          left: (viewport.width - CARD.width) / 2,
          side: "below" as const,
        };
    setSpot({
      step: def,
      index,
      visible: Boolean(picked?.visible),
      hole,
      card,
    });
  }, [index]);

  useLayoutEffect(() => {
    if (!open) {
      setSpot(null);
      return;
    }
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [open, measure]);

  useEffect(() => {
    if (!open) return;
    const def = TOUR_STEPS[index];
    if (!def || typeof document === "undefined") return;
    const picked = pickTourAnchor(def, document);
    if (!picked?.visible) return;
    picked.el.scrollIntoView({
      block: "nearest",
      behavior: reduced ? "auto" : "smooth",
    });
  }, [open, index, reduced]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" && e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const mapped = applyTourKey(e.key, index);
      if (mapped.done) close();
      else setIndex(mapped.index);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, index, close]);

  useModalFocus(open, cardRef, close, '[data-testid="studio-guide-replay"]');

  if (!open) return null;
  const current = spot?.step ?? TOUR_STEPS[index];
  if (!current) return null;
  const last = index >= TOUR_STEPS.length - 1;
  const fallback = !spot?.visible || !spot.hole;

  return (
    <div
      className={`studio-tour${reduced ? " studio-tour--static" : ""}`}
      data-testid="studio-tour"
      data-step={current.id}
    >
      {fallback || !spot?.hole ? <div className="studio-tour__mask" /> : null}
      {spot?.hole ? (
        <div
          className="studio-tour__spot"
          data-testid="studio-tour-spot"
          style={{
            top: spot.hole.top,
            left: spot.hole.left,
            width: spot.hole.width,
            height: spot.hole.height,
          }}
        />
      ) : null}
      <div
        ref={cardRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="studio-tour-title"
        className={`studio-tour__card${fallback ? " is-fallback" : ""}`}
        data-testid="studio-tour-card"
        data-fallback={fallback ? "hidden" : "visible"}
        style={fallback ? undefined : { top: spot?.card.top, left: spot?.card.left }}
      >
        <p className="studio-tour__progress" data-testid="studio-tour-progress">
          Step {index + 1} of {TOUR_STEPS.length}
        </p>
        <h2 id="studio-tour-title" className="studio-tour__title">
          {current.title}
        </h2>
        <p className="studio-tour__body">{current.body}</p>
        <div className="studio-tour__nav">
          <button
            type="button"
            data-testid="studio-tour-next"
            data-primary=""
            className="studio-tour__next"
            onClick={() => {
              const mapped = applyTourKey("ArrowRight", index);
              if (mapped.done) close();
              else setIndex(mapped.index);
            }}
          >
            {last ? "Done" : "Next"}
          </button>
          {index > 0 ? (
            <button
              type="button"
              data-testid="studio-tour-back"
              className="studio-tour__back"
              onClick={() => setIndex((n) => prevTourIndex(n))}
            >
              Back
            </button>
          ) : null}
          <button
            type="button"
            data-testid="studio-tour-skip"
            className="studio-tour__skip"
            onClick={close}
          >
            Skip
          </button>
        </div>
      </div>
    </div>
  );
}
