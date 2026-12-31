/** Studio onboarding: pipeline intro + spotlight tour. UI only. No ask-path. */

export const INTRO_KEY = "dms-studio-intro-dismissed";
export const ASK_KEY = "dms-try-ask-dismissed";

export type GuideAction = "intro" | "tour" | "dismiss";

export type TourStep = {
  id: string;
  /** First visible match wins. Later entries are fallbacks (mobile drawer, flag-off Create). */
  selectors: string[];
  title: string;
  body: string;
};

/** Live Studio / chrome anchors. Order is the investor walk. */
export const TOUR_STEPS: TourStep[] = [
  {
    id: "space",
    selectors: ["#space-switcher", "[data-tour='space']"],
    title: "Pick the Space",
    body: "A question can only see the Space you pick here. Switch Spaces to change which sources answers may use.",
  },
  {
    id: "connect",
    selectors: [
      "[data-testid='studio-sql-source']",
      "#connector",
      "[data-testid='studio-files']",
      "[data-testid='studio-sources-toggle']",
    ],
    title: "Connect sources",
    body: "Add Excel or CSV, or connect a database. Studio lands the tables this Space can ask about.",
  },
  {
    id: "ask",
    selectors: ["[data-testid='studio-chat-turn']", "[data-testid='studio-chat-question']"],
    title: "Ask and verify",
    body: "Ask in this Space. The model writes the SQL. DMS runs it read-only and checks every figure against the rows.",
  },
  {
    id: "sql",
    selectors: [
      "[data-testid='studio-sql']",
      "[data-testid='studio-chat-ontology']",
      "[data-testid='studio-chat-result']",
      "[data-testid='studio-certified']",
      "[data-testid='studio-chat-question']",
    ],
    title: "Inspect SQL and lineage",
    body: "Open the plan for tables, joins, and the SQL that ran. Citations and verified examples sit with the answer.",
  },
  {
    id: "create",
    selectors: [
      "[data-testid='create-docs-panel']",
      "[data-testid='create-docs-hook']",
      "[data-testid='create-surface']",
      "[data-testid='forecast-action-panel']",
      "[data-testid='studio-create']",
      "[data-testid='topbar-new']",
    ],
    title: "Reports and slides",
    body: "Turn verified answers into a deck or a document. Figures still have to trace to the executed rows.",
  },
];

export const PIPELINE_STAGES = [
  {
    id: "connect",
    n: 1,
    title: "Connect source",
    kicker: "Sources",
    body: "Excel, CSV, or a database land in a Space. Chat only sees what that Space is granted.",
  },
  {
    id: "schema",
    n: 2,
    title: "Inspect schema",
    kicker: "Schema",
    body: "The granted tables, columns, and links in this Space are the only context a question may use.",
  },
  {
    id: "ask",
    n: 3,
    title: "Ask with verified SQL",
    kicker: "Ask",
    body: "The model writes SQL. DMS runs it read-only and refuses a figure that is not in the rows.",
  },
  {
    id: "create",
    n: 4,
    title: "Export deck or app",
    kicker: "Export",
    body: "A deck, document, or app is built from those checked answers, not from a guessed number.",
  },
] as const;

export type PipelineStageId = (typeof PIPELINE_STAGES)[number]["id"];

const listeners = new Set<(action: GuideAction) => void>();

export function emitGuide(action: GuideAction): void {
  for (const fn of listeners) fn(action);
}

export function onGuide(fn: (action: GuideAction) => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

type FlagStore = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export function readGuideFlag(key: string, storage: FlagStore | null): boolean {
  if (!storage) return false;
  try {
    return storage.getItem(key) === "1";
  } catch {
    return false;
  }
}

export function writeGuideFlag(key: string, on: boolean, storage: FlagStore | null): void {
  if (!storage) return;
  try {
    if (on) storage.setItem(key, "1");
    else storage.removeItem(key);
  } catch {
    // Private mode: the card returns next visit.
  }
}

export function browserStorage(): FlagStore | null {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null;
  }
}

export function prefersReducedMotion(
  media: Pick<MediaQueryList, "matches"> | null | undefined,
): boolean {
  return media?.matches === true;
}

export function reducedMotionQuery(): MediaQueryList | null {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return null;
  return window.matchMedia("(prefers-reduced-motion: reduce)");
}

export function tourKeyAction(key: string): "next" | "back" | "skip" | null {
  if (key === "Escape") return "skip";
  if (key === "ArrowRight") return "next";
  if (key === "ArrowLeft") return "back";
  return null;
}

export function nextTourIndex(index: number, total = TOUR_STEPS.length): number {
  return Math.min(index + 1, total - 1);
}

export function prevTourIndex(index: number): number {
  return Math.max(index - 1, 0);
}

/** Pure key map for the tour. Tests and the overlay share this. */
export function applyTourKey(
  key: string,
  index: number,
  total = TOUR_STEPS.length,
): { index: number; done: boolean } {
  const action = tourKeyAction(key);
  if (action === "skip") return { index, done: true };
  if (action === "next") {
    if (index >= total - 1) return { index, done: true };
    return { index: nextTourIndex(index, total), done: false };
  }
  if (action === "back") return { index: prevTourIndex(index), done: false };
  return { index, done: false };
}

export function wrapPipelineStage(index: number, total = PIPELINE_STAGES.length): number {
  if (total <= 0) return 0;
  return ((index % total) + total) % total;
}

export function isAnchorVisible(el: Element | null): el is HTMLElement {
  if (!el || !(el instanceof HTMLElement)) return false;
  if (el.hidden || el.closest("[hidden]")) return false;
  if (typeof el.checkVisibility === "function" && !el.checkVisibility()) return false;
  if (el.getClientRects().length === 0) return false;
  if (typeof getComputedStyle === "function") {
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
  }
  return true;
}

/** First visible selector, else first present element (caller shows a fallback popover). */
export function pickTourAnchor(
  step: TourStep,
  root: ParentNode | null | undefined,
): { el: HTMLElement; visible: boolean } | null {
  if (!root) return null;
  let present: HTMLElement | null = null;
  for (const selector of step.selectors) {
    const found = root.querySelector(selector);
    if (!(found instanceof HTMLElement)) continue;
    if (!present) present = found;
    if (isAnchorVisible(found)) return { el: found, visible: true };
  }
  return present ? { el: present, visible: false } : null;
}

export type Box = { top: number; left: number; width: number; height: number; bottom: number };

export function popoverPlacement(
  target: Box,
  popover: { width: number; height: number },
  viewport: { width: number; height: number },
  gap = 12,
): { top: number; left: number; side: "below" | "above" } {
  const below = target.bottom + gap;
  const above = target.top - gap - popover.height;
  const fitsBelow = below + popover.height + gap <= viewport.height;
  const fitsAbove = above >= gap;
  const side: "below" | "above" = fitsBelow || !fitsAbove ? "below" : "above";
  const rawTop = side === "below" ? below : above;
  const top = Math.max(gap, Math.min(rawTop, viewport.height - popover.height - gap));
  const centered = target.left + target.width / 2 - popover.width / 2;
  const left = Math.max(gap, Math.min(centered, viewport.width - popover.width - gap));
  return { top, left, side };
}

export const SPOTLIGHT_PAD = 8;

export function spotlightRect(box: DOMRect, pad = SPOTLIGHT_PAD): Box {
  return {
    top: box.top - pad,
    left: box.left - pad,
    width: box.width + pad * 2,
    height: box.height + pad * 2,
    bottom: box.bottom + pad,
  };
}
