import type { ExplainBlock } from "./explain";

/**
 * Spec section 2.1 explain v1 JSON. The Studio panel and tests render this
 * shape. The backend writer on grok/explain-core emits the same keys.
 */
export const EXPLAIN_V1_JSON = {
  version: 1 as const,
  understood: "Total stock value per product category, current snapshot.",
  ontology: [
    { kind: "measure", id: "stock_value", label: "Stock value" },
    { kind: "object", id: "inventory", label: "Inventory" },
  ],
  tables: ["inventory", "products"],
  attempts: [
    {
      n: 1,
      by: "model",
      role: "sql",
      served_model: "<from OV>",
      sql: "WITH ... SELECT ...",
      gate: "join_verifier",
      result: "refused",
      reason_code: "unverified_join:cte_over_join",
      reason_text:
        "The query joins inventory to products inside a WITH block, and the join check cannot verify that yet.",
      rows: null,
    },
  ],
  row_count: null,
  stopped_because: {
    code: "unverified_join:cte_over_join",
    text: "The query joins inventory to products inside a WITH block, and the join check cannot verify that yet.",
  },
  missing: ["A confirmed link between inventory.product_id and products.id"],
  next: {
    kind: "askback",
    options: [
      { id: "a", label: "Use inventory.product_id = products.id (confirm this link)" },
      { id: "b", label: "Show stock value from inventory only, without category" },
    ],
  },
  stages: [
    { stage: "understand", status: "done", t_ms: 120 },
    { stage: "write", status: "done" },
    { stage: "check", status: "failed", detail: "join check" },
  ],
  redacted: ["1 ungranted table name hidden"],
} satisfies ExplainBlock;

export const EXPLAIN_V1_ANSWER_JSON = {
  version: 1 as const,
  understood: "Total stock value per product category, current snapshot.",
  ontology: [
    { kind: "measure", id: "stock_value", label: "Stock value" },
    { kind: "object", id: "inventory", label: "Inventory" },
  ],
  tables: ["inventory", "products"],
  attempts: [
    {
      n: 1,
      by: "model",
      role: "sql",
      sql: "SELECT category, SUM(stock_value) FROM inventory GROUP BY 1",
      gate: "join_verifier",
      result: "ok",
      rows: 4,
    },
  ],
  row_count: 4,
  stopped_because: null,
  missing: [],
  next: { kind: "done", options: [] },
  stages: [
    { stage: "understand", status: "done", t_ms: 80 },
    { stage: "write", status: "done", t_ms: 200 },
    { stage: "check", status: "done", t_ms: 310, detail: "join check" },
    { stage: "answer", status: "done", t_ms: 400 },
  ],
  redacted: [],
} satisfies ExplainBlock;
