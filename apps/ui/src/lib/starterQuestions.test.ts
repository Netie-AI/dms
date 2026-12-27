import { describe, expect, it } from "vitest";

import { FIXTURE_SPACES, SUGGESTED_QUESTIONS, starterQuestions } from "./fixtures";
import { questionsFromSchema } from "./schemaQuestions";

describe("starter questions", () => {
  it("never offers the demo pack's questions in a customer's Space", () => {
    expect(starterQuestions("8dc7a2f5-9690-4ca0-933a-c0ad13587865", [])).toEqual([]);
    expect(starterQuestions(null, undefined)).toEqual([]);
  });

  it("keeps what the answer itself offered", () => {
    expect(starterQuestions("8dc7a2f5-9690-4ca0-933a-c0ad13587865", ["Yes"])).toEqual(["Yes"]);
  });

  it("derives chips from loaded tables, not a hardcoded domain pack", () => {
    const schema = [
      {
        name: "kelopak_invoices",
        attributes: [
          { name: "amount", type: "decimal" },
          { name: "region", type: "varchar" },
        ],
      },
    ];
    const chips = starterQuestions(FIXTURE_SPACES[0].id, [], schema);
    expect(chips).toHaveLength(3);
    expect(chips[0]).toBe("How many rows are in kelopak invoices?");
    expect(chips[1]).toBe("What is the total of amount in kelopak invoices?");
    expect(chips[2]).toBe("Show kelopak invoices by region");
    expect(chips.join(" ")).not.toMatch(/SKU|warehouse|supplier country/i);
    expect(starterQuestions(FIXTURE_SPACES[0].id, [], [])).toEqual([]);
    expect(SUGGESTED_QUESTIONS.length).toBeGreaterThan(0);
  });
});

describe("questionsFromSchema", () => {
  it("returns nothing when no tables are loaded", () => {
    expect(questionsFromSchema([])).toEqual([]);
  });

  it("names the loaded tables and columns", () => {
    const chips = questionsFromSchema(
      [
        { name: "bronze.orders", attributes: [{ name: "qty", type: "integer" }, { name: "city", type: "text" }] },
        { name: "bronze.plants" },
      ],
      3,
    );
    expect(chips).toEqual([
      "How many rows are in orders?",
      "What is the total of qty in orders?",
      "Show orders by city",
    ]);
  });
});
