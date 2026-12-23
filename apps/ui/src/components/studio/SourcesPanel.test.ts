import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  leftOutWhy,
  meanwhile,
  refusal,
  statusLine,
  tableSize,
  testSource,
  whenRead,
  type ConnectedSource,
  type SourceKindInfo,
  type TestResult,
} from "@/lib/sources";
import { ConnectForm, SourceRow, TablePicker } from "./SourcesPanel";

const NOW = new Date(2026, 11, 23, 15, 0);
const at = (h: number, days = 0) => new Date(2026, 11, 23 - days, h, 5).toISOString();

const source = (over: Partial<ConnectedSource> = {}): ConnectedSource => ({
  source_id: "src_1",
  name: "Company books",
  kind: "mysql",
  label: "MySQL or MariaDB",
  address: "db.company.com:3306/books",
  line: "verified",
  mode: "daily",
  tables: [
    { name: "books.orders", rows: 40000, cut: false },
    { name: "books.lines", rows: 5000000, cut: true },
  ],
  last_read_at: at(9),
  copying: false,
  missing: [],
  problem: null,
  ...over,
});

const row = (s: ConnectedSource) =>
  renderToStaticMarkup(
    createElement(SourceRow, {
      source: s,
      busy: false,
      onCopy: () => undefined,
      onMode: () => undefined,
      onTables: () => undefined,
      onDisconnect: () => undefined,
      onLook: async () => null,
    }),
  );

const kinds: SourceKindInfo[] = [
  { kind: "postgresql", label: "PostgreSQL", port: 5432, place: "Database name", files: false, available: true, why: "" },
  { kind: "s3", label: "Files in Amazon S3", port: 443, place: "Bucket", files: true, available: false, why: "Off. The administrator turns it on with DMS_CONNECT_S3=1." },
];

afterEach(() => vi.unstubAllGlobals());

describe("words", () => {
  it("never shows an estimate as a count", () => {
    const t = { name: "a", about: false, view: false, problem: "" };
    expect(tableSize({ ...t, rows: 1 })).toBe("1 row");
    expect(tableSize({ ...t, rows: 160000 })).toBe("160,000 rows");
    expect(tableSize({ ...t, rows: 2300000, about: true })).toBe("about 2,300,000 rows");
    expect(tableSize({ ...t, rows: null })).toBe("rows not known");
    expect(tableSize({ ...t, rows: null, view: true })).toBe("view");
    expect(tableSize({ ...t, rows: null, files: 12, bytes: 200_000_000 })).toBe("12 files, 200 MB");
  });

  it("says when a source was last read", () => {
    expect(whenRead(null, NOW)).toBe("never");
    expect(whenRead(at(9), NOW)).toBe("today 09:05");
    expect(whenRead(at(23, 1), NOW)).toBe("yesterday 23:05");
    expect(whenRead(at(9, 20), NOW)).toBe("3 Dec 09:05");
    expect(statusLine(source(), NOW)).toBe("Daily copy, 2 tables. Last read today 09:05.");
    expect(statusLine(source({ copying: true }), NOW)).toBe("Copying 2 tables now.");
    expect(statusLine(source({ mode: "live", last_read_at: null }), NOW)).toBe(
      "Live, 2 tables. Not read yet.",
    );
  });

  it("says what questions use while a copy fails", () => {
    expect(meanwhile(source(), NOW)).toContain("Questions still use the copy from today 09:05.");
    expect(meanwhile(source({ last_read_at: null }), NOW)).toContain("There is no copy yet");
    expect(meanwhile(source({ mode: "live" }), NOW)).toContain("cannot be answered");
  });

  it("names what was left out and why", () => {
    expect(leftOutWhy("not_csv_or_parquet")).toBe("not CSV or Parquet");
    expect(leftOutWhy("name_taken_by:a-b.csv")).toBe("same table name as a-b.csv");
  });
});

describe("a connected source", () => {
  it("shows the problem, the fix, and what still works", () => {
    const html = row(
      source({
        problem: { code: "auth", said: "The server refused the login.", fix: "Check the password.", at: null },
      }),
    );
    expect(html).toContain('data-code="auth"');
    expect(html).toContain("The server refused the login.");
    expect(html).toContain("Check the password.");
    expect(html).toContain("Questions still use the copy");
  });

  it("offers a copy only where there is one", () => {
    expect(row(source())).toContain("Copy now");
    expect(row(source({ mode: "live" }))).not.toContain("Copy now");
  });
});

describe("choosing tables", () => {
  const found: Extract<TestResult, { ok: true }> = {
    ok: true,
    login: "k1",
    line: "verified",
    tables: [
      { name: "public.orders", rows: 5, about: false, view: false, problem: "" },
      { name: "huge", rows: null, about: false, view: false, files: 3, bytes: 9e9, problem: "byte_limit" },
    ],
    left_out: [{ name: "notes.docx", why: "not_csv_or_parquet" }],
    left_out_count: 1,
    listing_complete: false,
  };
  const html = renderToStaticMarkup(
    createElement(TablePicker, { found, picked: new Set(["public.orders"]), onPick: () => undefined }),
  );

  it("counts the choice and says what cannot be chosen", () => {
    expect(html).toContain("1 of 2 chosen");
    expect(html).toContain("too large for the limit set here");
    expect(html).toContain("1 file is not a table");
    expect(html).toContain("so this is not all of them");
  });
});

describe("the form", () => {
  it("has no box that shows a password and says why a kind is off", () => {
    const html = renderToStaticMarkup(
      createElement(ConnectForm, { kinds, spaceId: "s", onDone: () => undefined }),
    );
    expect(html).toContain('type="password"');
    expect(html).toContain("kept in OpenVault and is not shown again");
    expect(html).toContain("DMS_CONNECT_S3=1");
    expect(html).not.toMatch(/[\u2013\u2014]/);
  });

  it("sends the login once, in the body and not in the address", async () => {
    const sent: [string, RequestInit][] = [];
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      sent.push([url, init]);
      return new Response(JSON.stringify({ detail: [{ input: "s3cret-pw" }] }), { status: 422 });
    });
    const place = { kind: "mysql", host: "h", port: 3306, database: "d", line: "verified" as const };
    const failed = await testSource("sp 1", place, "ro", "s3cret-pw").catch((e: Error) => e.message);
    expect(sent[0][0]).toBe("/api/v1/spaces/sp%201/connected-sources/test");
    expect(JSON.parse(String(sent[0][1].body)).password).toBe("s3cret-pw");
    expect(failed).toBe(refusal(422, null));
    expect(failed).not.toContain("s3cret-pw");
  });
});
