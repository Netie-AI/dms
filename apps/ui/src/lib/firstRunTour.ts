/** First-run product tour. Storage and step list only. No ask, no Create run. */

import { SUGGESTED_QUESTIONS } from "@/lib/fixtures";
import { CEO_NAV_IDS, ceoSafeHref, type ProductMode } from "@/lib/productMode";

export const TOUR_STORAGE_KEY = "dms-first-run-tour";
export const TOUR_REPLAY_EVENT = "dms-tour-replay";

export type TourStepId = "guide" | "ask" | "data" | "trust" | "create";

export type TourStep = {
  id: TourStepId;
  title: string;
  body: string;
  /** In-app path, or null when the step stays on the current page. */
  href: string | null;
};

export type TourRecord = { status: "open"; step: number } | { status: "done" };

const HIDDEN_IN_CREAM = ["/studio", "/ontology", "/admin", "/amend", "/runs", "/audit"];

export function parseTourRecord(raw: string | null): TourRecord {
  if (raw === "done") return { status: "done" };
  if (raw == null || raw === "") return { status: "open", step: 0 };
  const n = Number(raw);
  if (Number.isInteger(n) && n >= 0) return { status: "open", step: n };
  return { status: "open", step: 0 };
}

export function serializeTourRecord(record: TourRecord): string {
  return record.status === "done" ? "done" : String(record.step);
}

export function readTourRecord(): TourRecord {
  if (typeof window === "undefined") return { status: "done" };
  try {
    return parseTourRecord(window.localStorage.getItem(TOUR_STORAGE_KEY));
  } catch {
    return { status: "open", step: 0 };
  }
}

export function writeTourRecord(record: TourRecord): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TOUR_STORAGE_KEY, serializeTourRecord(record));
  } catch {
    // Private mode: the tour returns next visit.
  }
}

/** Existing starter chips. Never a second hand-typed list. */
export function tourQuestions(fromContext: string[] | undefined): string[] {
  const live = (fromContext ?? []).map((q) => q.trim()).filter(Boolean);
  return live.length ? live : [...SUGGESTED_QUESTIONS];
}

export function tourSteps(opts: {
  mode: ProductMode;
  readyGuide: boolean;
  includeCreate: boolean;
}): TourStep[] {
  const steps: TourStep[] = [];
  if (opts.readyGuide && opts.mode === "graphite") {
    steps.push({
      id: "guide",
      title: "Getting started",
      body: "The numbered list on Studio is your setup. Confirm each step when you are ready.",
      href: "/studio",
    });
  }
  steps.push(
    {
      id: "ask",
      title: "Ask a question",
      body: "Type in the box, or put a starter question in it. Nothing is sent until you press Ask.",
      href: "/",
    },
    {
      id: "data",
      title: "See where the data lives",
      body: "Library and Spaces show the files and tables a question can use.",
      href: "/library",
    },
    {
      id: "trust",
      title: "Trust the badge",
      body: "A green badge means the number came from your data. If we cannot stand behind a figure, we say so.",
      href: "/trust",
    },
  );
  if (opts.includeCreate) {
    steps.push({
      id: "create",
      title: "Start a doc, deck, or app",
      body: "After an answer, + New can save a document, slides, or an app from that answer. This tour will not run one.",
      href: "/",
    });
  }
  return steps.map((step) => ({ ...step, href: creamSafeHref(opts.mode, step.href) }));
}

/** Drop or rewrite a path the cream nav hides. */
export function creamSafeHref(mode: ProductMode, href: string | null): string | null {
  if (href == null) return null;
  if (href === "/studio" || href === "/ontology" || href === "/audit") {
    return ceoSafeHref(mode, href);
  }
  if (mode === "cream" && HIDDEN_IN_CREAM.includes(href)) return "/library";
  return href;
}

const CREAM_HREFS = new Set<string>(["/", "/spaces", "/library", "/trust"]);

/** True when every step path is a cream-visible surface (or has no path). */
export function tourIsCreamSafe(steps: TourStep[]): boolean {
  const allowed = new Set<string>(CEO_NAV_IDS.map((id) => (id === "chat" ? "/" : `/${id}`)));
  for (const id of CREAM_HREFS) allowed.add(id);
  return steps.every((step) => step.href == null || allowed.has(step.href));
}

type Fill = (question: string) => void;
const fills = new Set<Fill>();

export function onTourFill(fn: Fill): () => void {
  fills.add(fn);
  return () => {
    fills.delete(fn);
  };
}

/** Put text in the composer. Does not submit. */
export function fillTourComposer(question: string): void {
  for (const fn of fills) fn(question);
}

export function requestTourReplay(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new Event(TOUR_REPLAY_EVENT));
}
