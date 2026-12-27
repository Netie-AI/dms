import type { SchemaObject } from "./schemaQuestions";
import { questionsFromSchema } from "./schemaQuestions";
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
 * Chips under an answer and in an empty chat: what the answer offered, else
 * three questions derived from the loaded schema. Never a hardcoded domain pack.
 */
export function starterQuestions(
  _activeSpaceId: string | null,
  offered: string[] | null | undefined,
  schema: SchemaObject[] = [],
): string[] {
  if (offered?.length) return offered;
  return questionsFromSchema(schema);
}
