import type { SpaceSummary } from "./types";

export const FIXTURE_SPACES: SpaceSummary[] = [
  {
    id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
    name: "Finance",
    source_count: 3,
    member_count: 1,
  },
  {
    id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
    name: "Warehouse Ops",
    source_count: 2,
    member_count: 1,
  },
];

/** Questions the empty chat offers as chips. */
export const SUGGESTED_QUESTIONS = [
  "What is our total spend by supplier country?",
  "What is total stock value by category?",
  "Top 5 selling SKUs by revenue",
  "How many SKUs do we have in inventory?",
  "Show warehouse capacity utilisation",
  "Show top 3 category sales",
];

/**
 * Chips under an answer and in an empty chat: what the answer offered, else the
 * demo pack's questions, which only make sense in the demo Spaces.
 */
export function starterQuestions(
  activeSpaceId: string | null,
  offered: string[] | null | undefined,
): string[] {
  if (offered?.length) return offered;
  return FIXTURE_SPACES.some((s) => s.id === activeSpaceId) ? SUGGESTED_QUESTIONS : [];
}
