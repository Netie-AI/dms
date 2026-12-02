import { describe, expect, it } from "vitest";
import { displaySource, displaySql } from "./displaySafe";

const PLANTED = "PLANTED_DSN_PASS";
const ORIGIN = "file:///tmp/PLANTED_ORIGIN_URI.xlsx";
const SNIPPET = `password=${PLANTED} keep this chunk`;
const UNGRANTED = "PLANTED_UNGRANTED_COL";

describe("displaySql", () => {
  it("redacts a DSN and a password assignment, keeps the SELECT", () => {
    const sql = `SELECT month FROM sales -- postgres://reader:${PLANTED}@db.example.test/sales password=${PLANTED}`;
    const out = displaySql(sql);
    expect(out).toContain("SELECT month FROM sales");
    expect(out).not.toContain(PLANTED);
    expect(out).not.toContain("postgres://");
    expect(out).toContain("[redacted]");
    expect(out).toMatch(/password\s*=\s*\[redacted\]/i);
  });

  it("redacts a provider key shape and a Bearer token", () => {
    const sql = `SELECT 1 -- ov_PLANTEDFAKE0001 Bearer gsk_PLANTEDFAKE0002`;
    const out = displaySql(sql);
    expect(out).not.toContain("ov_PLANTED");
    expect(out).not.toContain("gsk_PLANTED");
    expect(out).not.toContain("Bearer gsk_");
    expect(out).toContain("[redacted]");
  });

  it("does not treat a token column name as a secret", () => {
    const sql = "SELECT token FROM sales";
    expect(displaySql(sql)).toBe(sql);
  });
});

describe("displaySource", () => {
  it("keeps container, drops origin_uri and snippet, and drops an ungranted member", () => {
    const got = displaySource(
      {
        ref_id: "src_sales",
        container: "sales",
        member: UNGRANTED,
        kind: "sql",
        origin_uri: ORIGIN,
        snippet: SNIPPET,
        extra: PLANTED,
      },
      new Set(["month", "rev"]),
    );
    expect(got).toEqual({ ref_id: "src_sales", container: "sales" });
    expect(JSON.stringify(got)).not.toContain(PLANTED);
    expect(JSON.stringify(got)).not.toContain(ORIGIN);
    expect(JSON.stringify(got)).not.toContain("origin_uri");
    expect(JSON.stringify(got)).not.toContain("snippet");
    expect(JSON.stringify(got)).not.toContain(UNGRANTED);
  });

  it("keeps a member that is an executed row column", () => {
    const got = displaySource(
      { ref_id: "src_sales", container: "sales", member: "rev" },
      new Set(["month", "rev"]),
    );
    expect(got).toEqual({ ref_id: "src_sales", container: "sales", member: "rev" });
  });
});
