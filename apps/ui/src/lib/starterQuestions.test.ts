import { describe, expect, it } from "vitest";

import { FIXTURE_SPACES, SUGGESTED_QUESTIONS, starterQuestions } from "./fixtures";
import { questionsFromSchema } from "./schemaQuestions";

describe("starter questions", () => {
  it("never offers the demo pack's questions in a customer's Space", () => {
    expect(starterQuestions("8dc7a2f5-9690-4ca0-933a-c0ad13587865", [])).toEqual([]);
    expect(starterQuestions(null, undefined)).toEqual([]);
  });

  it("keeps what the answer itself offered", () => {
    const schema = [{ name: "ignored_table", attributes: [{ name: "amount", type: "decimal" }] }];
    expect(starterQuestions("8dc7a2f5-9690-4ca0-933a-c0ad13587865", ["Yes"], schema)).toEqual([
      "Yes",
    ]);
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

  it("does not total a year, code, or rate column", () => {
    const chips = questionsFromSchema(
      [
        {
          name: "facts",
          attributes: [
            { name: "year", type: "integer" },
            { name: "tax_rate", type: "decimal" },
            { name: "region_code", type: "integer" },
            { name: "amount", type: "decimal" },
            { name: "region", type: "text" },
          ],
        },
      ],
      3,
    );
    expect(chips.join(" ")).not.toMatch(/total of year/i);
    expect(chips.join(" ")).not.toMatch(/total of tax rate/i);
    expect(chips.join(" ")).not.toMatch(/total of region code/i);
    expect(chips).toContain("What is the total of amount in facts?");
  });

  it("prefers ontology measure names the API already returned", () => {
    const chips = questionsFromSchema(
      [
        {
          name: "facts",
          attributes: [{ name: "amount", type: "decimal" }],
          measures: ["invoice_total"],
        },
      ],
      3,
    );
    expect(chips[0]).toBe("What is invoice total?");
    expect(chips.join(" ")).not.toMatch(/SKU|warehouse|supplier country/i);
  });
});
