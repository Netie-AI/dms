import { describe, expect, it } from "vitest";
import { layout, plainLabels, spellingsIn, starters, tablesIn, type ContextMap, type MapTable } from "./contextLens";

const table = (label: string): MapTable => ({ name: `bronze.${label}`, label, rows: 1, columns: [], definitions: false });
const tables = ["ks_invoices", "ks_invoice_lines", "ks_customers", "ks_products", "ks_stock"].map(table);
const map: ContextMap = {
  tables,
  links: [
    { from: "bronze.ks_invoice_lines", column: "a", to: "bronze.ks_invoices", ref_column: "a" },
    { from: "bronze.ks_invoices", column: "b", to: "bronze.ks_customers", ref_column: "b" },
  ],
  terms: [{ name: "Sales", text: "x", source: "s" }],
  spellings: [{ table: "bronze.ks_customers", column: "state", values: ["P. Pinang", "Pulau Pinang"] }],
};

describe("context map", () => {
  it("drops a prefix only when every table has it", () => {
    expect([...plainLabels(tables).values()][1]).toBe("invoice lines");
    expect([...plainLabels([table("orders"), table("ks_stock")]).values()]).toEqual(["orders", "ks stock"]);
    expect([...plainLabels([table("ks_stock")]).values()]).toEqual(["ks stock"]);
  });
  it("finds the tables a query reads, by whole name", () => {
    expect([...tablesIn("select 1 from bronze.ks_invoice_lines l", tables)]).toEqual(["bronze.ks_invoice_lines"]);
  });
  it("credits spellings only when the query uses more than one", () => {
    expect(spellingsIn("state in ('P. Pinang', 'Pulau Pinang')", map)).toHaveLength(1);
    expect(spellingsIn("state = 'Pulau Pinang'", map)).toHaveLength(0);
  });
  it("offers questions this data can take", () => {
    expect(starters(map)).toEqual(["How many customers are in Pulau Pinang?", "What were total sales last month?"]);
    expect(starters({ ...map, terms: [], spellings: [] })).toEqual([]);
  });
  it("places every table once, inside the frame", () => {
    const spots = layout(tables, map.links, 800, 420);
    expect(spots.size).toBe(tables.length);
    expect(new Set([...spots.values()].map((s) => `${Math.round(s.x)},${Math.round(s.y)}`)).size).toBe(tables.length);
    for (const s of spots.values()) expect(s.x > 60 && s.x < 740 && s.y >= 30 && s.y <= 390).toBe(true);
  });
});
