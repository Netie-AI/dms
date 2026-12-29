import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import "./waiting.css";

/**
 * FILM-20. The Netie figure beside the waiting steps: an arch-shaped talking block with a face,
 * drawn here in SVG and CSS. Its mood is set by the caller from the real stage only.
 * It never says how long is left. With reduced motion it is a still picture with no listeners.
 */
export type FigureMood = "lookup" | "read" | "write" | "check" | "pleased" | "sorry";

export const MOOD_WORDS: Record<FigureMood, string> = {
  lookup: "looking up",
  read: "reading",
  write: "writing",
  check: "checking",
  pleased: "pleased",
  sorry: "sorry",
};

export type Flake = { x: number; y: number; r: number; vy: number; drift: number; phase: number };

const SNOW_COUNT = 18;
const PART_RADIUS = 26;
const PUPIL_MAX = 2.4;

/** Flakes spread over the slot. `rand` is injectable so tests are exact. */
export function makeFlakes(count: number, w: number, h: number, rand: () => number = Math.random): Flake[] {
  const out: Flake[] = [];
  for (let i = 0; i < count; i += 1) {
    out.push({
      x: rand() * w,
      y: rand() * h,
      r: 0.8 + rand() * 1.6,
      vy: 8 + rand() * 14,
      drift: 4 + rand() * 6,
      phase: rand() * Math.PI * 2,
    });
  }
  return out;
}

/**
 * One snow step. Flakes fall, sway, wrap at the bottom, and part around the pointer
 * (`pointer` in slot pixels, or null when the pointer is away).
 */
export function stepSnow(
  flakes: Flake[],
  dtMs: number,
  w: number,
  h: number,
  pointer: { x: number; y: number } | null,
): void {
  const dt = Math.min(dtMs, 64) / 1000;
  for (const f of flakes) {
    f.phase += dt * 1.3;
    f.y += f.vy * dt;
    f.x += Math.sin(f.phase) * f.drift * dt;
    if (pointer) {
      const dx = f.x - pointer.x;
      const dy = f.y - pointer.y;
      const d2 = dx * dx + dy * dy;
      if (d2 < PART_RADIUS * PART_RADIUS) {
        const d = Math.sqrt(d2) || 0.001;
        const push = (PART_RADIUS - d) * 0.35;
        f.x += (dx / d) * push;
        f.y += (dy / d) * push * 0.5;
      }
    }
    if (f.y - f.r > h) {
      f.y = -f.r;
    }
    if (f.x < -4) f.x = w + 4;
    else if (f.x > w + 4) f.x = -4;
  }
}

/** Pupil offset in SVG units toward a point, capped so the eyes stay in the face. */
export function pupilOffset(cx: number, cy: number, px: number, py: number, max = PUPIL_MAX): { x: number; y: number } {
  const dx = px - cx;
  const dy = py - cy;
  const d = Math.sqrt(dx * dx + dy * dy);
  if (d < 1) return { x: 0, y: 0 };
  const k = Math.min(1, d / 160) * max;
  return { x: (dx / d) * k, y: (dy / d) * k };
}

/** Keep the figure inside its own slot so it never covers the steps or a button. */
export function clampOffset(
  x: number,
  y: number,
  slotW: number,
  slotH: number,
  figW: number,
  figH: number,
): { x: number; y: number } {
  const maxX = Math.max(0, (slotW - figW) / 2);
  const maxY = Math.max(0, slotH - figH);
  return { x: Math.max(-maxX, Math.min(maxX, x)), y: Math.max(-maxY, Math.min(0, y)) };
}

/** True while the browser asks for reduced motion. */
export function usePrefersReducedMotion(): boolean {
  const query = "(prefers-reduced-motion: reduce)";
  const [reduced, setReduced] = useState(
    () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches,
  );
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const media = window.matchMedia(query);
    const sync = () => setReduced(media.matches);
    sync();
    media.addEventListener("change", sync);
    return () => media.removeEventListener("change", sync);
  }, []);
  return reduced;
}

function Brows({ mood }: { mood: FigureMood }) {
  if (mood === "sorry") {
    return (
      <g className="wf-brows" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" fill="none">
        <path d="M17 19.5 L23 21.5" />
        <path d="M41 21.5 L47 19.5" />
      </g>
    );
  }
  const lift = mood === "lookup" ? -2 : mood === "pleased" ? -1 : 0;
  return (
    <g className="wf-brows" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" fill="none">
      <path d={`M17 ${21 + lift} Q20 ${19 + lift} 23 ${21 + lift}`} />
      <path d={`M41 ${21 + lift} Q44 ${19 + lift} 47 ${21 + lift}`} />
    </g>
  );
}

function Mouth({ mood }: { mood: FigureMood }) {
  const common = { stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round" as const, fill: "none" };
  switch (mood) {
    case "pleased":
      return <path className="wf-mouth" d="M25 37 Q32 44 39 37" {...common} />;
    case "sorry":
      return <path className="wf-mouth" d="M26 41 Q32 36 38 41" {...common} />;
    case "lookup":
      return <ellipse className="wf-mouth" cx="32" cy="39" rx="2.4" ry="2.8" {...common} />;
    case "write":
      return <path className="wf-mouth" d="M28 39 Q32 40.5 36 38.5" {...common} />;
    default:
      return <path className="wf-mouth wf-talk" d="M27 38.5 Q32 41.5 37 38.5" {...common} />;
  }
}

function Prop({ mood }: { mood: FigureMood }) {
  if (mood === "read") {
    return (
      <g className="wf-prop wf-book" aria-hidden="true">
        <path d="M18 56 L32 59 L46 56 L46 66 L32 69 L18 66 Z" fill="var(--color-panel, #fff)" stroke="currentColor" strokeWidth="1.2" />
        <path d="M32 59 L32 69" stroke="currentColor" strokeWidth="1" />
        <path d="M21 60 L29 61.6 M21 63 L29 64.6 M35 61.6 L43 60 M35 64.6 L43 63" stroke="currentColor" strokeWidth="0.7" opacity="0.6" />
      </g>
    );
  }
  if (mood === "write") {
    return (
      <g className="wf-prop wf-pencil" aria-hidden="true">
        <path d="M20 66 L44 58" stroke="currentColor" strokeWidth="0.8" opacity="0.5" strokeDasharray="2 2" />
        <g className="wf-pencil-tip">
          <rect x="42" y="50" width="4" height="13" rx="1" transform="rotate(35 44 56)" fill="var(--color-accent, #2563eb)" />
          <path d="M40.6 61.3 L39.2 64.6 L42.2 62.6 Z" fill="currentColor" />
        </g>
      </g>
    );
  }
  if (mood === "check") {
    return (
      <g className="wf-prop wf-lens" aria-hidden="true">
        <circle cx="46" cy="58" r="6" fill="none" stroke="currentColor" strokeWidth="1.6" />
        <path d="M50.5 62.5 L55 67" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </g>
    );
  }
  if (mood === "pleased") {
    return (
      <g className="wf-prop" aria-hidden="true">
        <circle cx="17" cy="35" r="3" fill="var(--color-accent, #2563eb)" opacity="0.25" />
        <circle cx="47" cy="35" r="3" fill="var(--color-accent, #2563eb)" opacity="0.25" />
      </g>
    );
  }
  if (mood === "sorry") {
    return (
      <g className="wf-prop" aria-hidden="true">
        <path d="M51 16 Q53 20 51 22 Q49 20 51 16 Z" fill="var(--color-accent, #2563eb)" opacity="0.5" />
      </g>
    );
  }
  return null;
}

/** The drawing alone. Exported so a still picture renders with no listeners. */
export function FigureArt({
  mood,
  leftPupil,
  rightPupil,
}: {
  mood: FigureMood;
  leftPupil?: (el: SVGGElement | null) => void;
  rightPupil?: (el: SVGGElement | null) => void;
}) {
  const happyEyes = mood === "pleased";
  const lookUp = mood === "lookup" ? -2 : 0;
  const lookDown = mood === "read" || mood === "write" ? 1.6 : 0;
  return (
    <svg viewBox="0 0 64 76" className="wf-art" data-mood={mood} aria-hidden="true" focusable="false">
      <ellipse cx="32" cy="73" rx="17" ry="2.4" className="wf-shadow" />
      <g className="wf-body-g">
        {/* Arch-shaped block with a short speech tail at the lower left. */}
        <path
          className="wf-body"
          d="M10 70 L10 30 A22 22 0 0 1 54 30 L54 70 L18 70 L12 75 L13 70 Z"
          strokeWidth="1.6"
          strokeLinejoin="round"
        />
        <path className="wf-sheen" d="M15 30 A17 17 0 0 1 26 13.5" fill="none" strokeWidth="2" strokeLinecap="round" />
        <Brows mood={mood} />
        {happyEyes ? (
          <g stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" fill="none">
            <path d="M17 29 Q20 25.5 23 29" />
            <path d="M41 29 Q44 25.5 47 29" />
          </g>
        ) : (
          <g className="wf-eyes">
            <circle cx="20" cy="28" r="4.6" className="wf-eye-white" />
            <circle cx="44" cy="28" r="4.6" className="wf-eye-white" />
            <g ref={leftPupil}>
              <g className="wf-scan">
                <circle cx="20" cy={28 + lookUp + lookDown} r="2.1" fill="currentColor" />
              </g>
            </g>
            <g ref={rightPupil}>
              <g className="wf-scan">
                <circle cx="44" cy={28 + lookUp + lookDown} r="2.1" fill="currentColor" />
              </g>
            </g>
            <g className="wf-lids">
              <rect x="15" y="23" width="10" height="10" className="wf-lid" />
              <rect x="39" y="23" width="10" height="10" className="wf-lid" />
            </g>
          </g>
        )}
        <Mouth mood={mood} />
        <Prop mood={mood} />
      </g>
    </svg>
  );
}

type Props = {
  mood: FigureMood;
  /** Forced still picture (tests, or the caller's own reduced-motion read). */
  still?: boolean;
};

const FIG_W = 64;
const FIG_H = 76;

/**
 * Interactive figure in its own slot. Eyes follow the pointer, a press makes it hop, and a drag
 * moves it inside the slot only. Snow falls behind it and parts around the pointer.
 * Everything stops while the tab is hidden. It never takes focus on pointer press.
 */
export function WaitingFigure({ mood, still = false }: Props) {
  const reducedPref = usePrefersReducedMotion();
  const reduced = still || reducedPref;
  const slotRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const figRef = useRef<HTMLButtonElement | null>(null);
  const leftRef = useRef<SVGGElement | null>(null);
  const rightRef = useRef<SVGGElement | null>(null);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [hop, setHop] = useState(0);
  const [hidden, setHidden] = useState(() => typeof document !== "undefined" && document.visibilityState === "hidden");
  const drag = useRef<{ id: number; sx: number; sy: number; ox: number; oy: number; moved: boolean } | null>(null);

  useEffect(() => {
    if (typeof document === "undefined") return;
    const sync = () => setHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", sync);
    return () => document.removeEventListener("visibilitychange", sync);
  }, []);

  // One loop for snow and eyes. It runs only while visible and motion is allowed.
  useEffect(() => {
    if (reduced || hidden) return;
    const slot = slotRef.current;
    const canvas = canvasRef.current;
    if (!slot || !canvas) return;
    const ctx = canvas.getContext("2d");
    let w = slot.clientWidth;
    let h = slot.clientHeight;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const size = () => {
      w = slot.clientWidth;
      h = slot.clientHeight;
      canvas.width = Math.max(1, Math.round(w * dpr));
      canvas.height = Math.max(1, Math.round(h * dpr));
    };
    size();
    const flakes = makeFlakes(SNOW_COUNT, w, h);
    // Layout is read only in the pointer handler, never inside a frame.
    let local: { x: number; y: number } | null = null;
    let eyes: [number, number, number, number] | null = null;
    const onMove = (event: globalThis.PointerEvent) => {
      const rect = slot.getBoundingClientRect();
      const near =
        event.clientX >= rect.left - PART_RADIUS && event.clientX <= rect.right + PART_RADIUS &&
        event.clientY >= rect.top - PART_RADIUS && event.clientY <= rect.bottom + PART_RADIUS;
      local = near ? { x: event.clientX - rect.left, y: event.clientY - rect.top } : null;
      const fig = figRef.current;
      if (fig) {
        const fr = fig.getBoundingClientRect();
        const scale = fr.width / FIG_W || 1;
        const l = pupilOffset(fr.left + 20 * scale, fr.top + 28 * scale, event.clientX, event.clientY);
        const r = pupilOffset(fr.left + 44 * scale, fr.top + 28 * scale, event.clientX, event.clientY);
        eyes = [l.x, l.y, r.x, r.y];
      }
    };
    const onLeave = () => {
      local = null;
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    document.addEventListener("pointerleave", onLeave);
    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(size) : null;
    ro?.observe(slot);
    const color = getComputedStyle(canvas).color || "rgb(120,130,150)";
    let last = performance.now();
    let raf = 0;
    const frame = (now: number) => {
      const dt = now - last;
      last = now;
      stepSnow(flakes, dt, w, h, local);
      if (ctx) {
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);
        ctx.fillStyle = color;
        ctx.globalAlpha = 0.45;
        ctx.beginPath();
        for (const f of flakes) {
          ctx.moveTo(f.x + f.r, f.y);
          ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        }
        ctx.fill();
      }
      if (eyes) {
        leftRef.current?.setAttribute("transform", `translate(${eyes[0].toFixed(2)} ${eyes[1].toFixed(2)})`);
        rightRef.current?.setAttribute("transform", `translate(${eyes[2].toFixed(2)} ${eyes[3].toFixed(2)})`);
        eyes = null;
      }
      raf = window.requestAnimationFrame(frame);
    };
    raf = window.requestAnimationFrame(frame);
    slot.dataset.loop = "on";
    return () => {
      slot.dataset.loop = "off";
      window.cancelAnimationFrame(raf);
      window.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerleave", onLeave);
      ro?.disconnect();
    };
  }, [reduced, hidden]);

  const bounds = () => {
    const slot = slotRef.current;
    const fig = figRef.current;
    return {
      w: slot?.clientWidth ?? FIG_W,
      h: slot?.clientHeight ?? FIG_H,
      fw: fig?.offsetWidth ?? FIG_W,
      fh: fig?.offsetHeight ?? FIG_H,
    };
  };

  const onPointerDown = (event: PointerEvent<HTMLButtonElement>) => {
    // Keep focus where it is (the composer). A press is not a focus move.
    event.preventDefault();
    if (reduced) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    drag.current = { id: event.pointerId, sx: event.clientX, sy: event.clientY, ox: offset.x, oy: offset.y, moved: false };
  };
  const onPointerMove = (event: PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    if (!d || d.id !== event.pointerId) return;
    const dx = event.clientX - d.sx;
    const dy = event.clientY - d.sy;
    if (!d.moved && dx * dx + dy * dy < 16) return;
    d.moved = true;
    const b = bounds();
    setOffset(clampOffset(d.ox + dx, d.oy + dy, b.w, b.h, b.fw, b.fh));
  };
  const onPointerUp = (event: PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    drag.current = null;
    if (!d || d.id !== event.pointerId) return;
    if (!d.moved) setHop((n) => n + 1);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (reduced) return;
    const step = event.shiftKey ? 16 : 6;
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [-step, 0],
      ArrowRight: [step, 0],
      ArrowUp: [0, -step],
      ArrowDown: [0, step],
    };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    const b = bounds();
    setOffset((o) => clampOffset(o.x + move[0], o.y + move[1], b.w, b.h, b.fw, b.fh));
  };

  const classes = ["wf-slot", reduced ? "wf-still" : "", hidden ? "wf-paused" : ""].filter(Boolean).join(" ");
  return (
    <div ref={slotRef} className={classes} data-testid="waiting-figure" data-mood={mood} data-still={reduced ? "1" : "0"}>
      {reduced ? null : <canvas ref={canvasRef} className="wf-snow" aria-hidden="true" data-testid="waiting-snow" />}
      <button
        ref={figRef}
        type="button"
        className="wf-fig"
        data-testid="waiting-figure-button"
        aria-label={`Netie figure, ${MOOD_WORDS[mood]}. Press to make it hop. Arrow keys move it.`}
        disabled={reduced}
        style={{ transform: `translate(${offset.x}px, ${offset.y}px)` }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => {
          drag.current = null;
        }}
        onClick={(event) => {
          // Keyboard Enter / Space arrive as a click with detail 0. Pointer presses hop in pointerup.
          if (event.detail === 0 && !reduced) setHop((n) => n + 1);
        }}
        onKeyDown={onKeyDown}
      >
        <span key={hop} className={hop > 0 && !reduced ? "wf-hop" : "wf-rest"} data-testid="waiting-figure-hop" data-hops={hop}>
          <FigureArt
            mood={mood}
            leftPupil={(el) => {
              leftRef.current = el;
            }}
            rightPupil={(el) => {
              rightRef.current = el;
            }}
          />
        </span>
      </button>
    </div>
  );
}
