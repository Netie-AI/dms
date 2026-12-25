import { describe, expect, it } from "vitest";

import { FIXTURE_SPACES, SUGGESTED_QUESTIONS, starterQuestions } from "./fixtures";

describe("starter questions", () => {
  it("never offers the demo pack's questions in a customer's Space", () => {
    expect(starterQuestions("8dc7a2f5-9690-4ca0-933a-c0ad13587865", [])).toEqual([]);
    expect(starterQuestions(null, undefined)).toEqual([]);
  });

  it("keeps what the answer itself offered", () => {
    expect(starterQuestions("8dc7a2f5-9690-4ca0-933a-c0ad13587865", ["Yes"])).toEqual(["Yes"]);
  });

  it("still offers them in the demo Spaces", () => {
    expect(starterQuestions(FIXTURE_SPACES[0].id, [])).toEqual(SUGGESTED_QUESTIONS);
  });
});
