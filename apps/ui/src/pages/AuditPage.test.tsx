import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { AUDIT_EMPTY, LedgerList, VerifyResult, checkRecord, loadLedger } from "@/pages/AuditPage";

const reply = (status: number, body: unknown) => async () =>
  new Response(typeof body === "string" ? body : JSON.stringify(body), { status });

const ledgerHtml = async (f: () => Promise<Response>) =>
  renderToStaticMarkup(
    createElement(
      MemoryRouter,
      null,
      createElement(LedgerList, { state: await loadLedger(f), onRetry: () => undefined }),
    ),
  );
const verifyHtml = async (f: () => Promise<Response>) =>
  renderToStaticMarkup(createElement(VerifyResult, { state: await checkRecord(f) }));

describe("audit ledger list", () => {
  it("a 403 says the reader is not allowed, not 'no entries'", async () => {
    const html = await ledgerHtml(reply(403, { detail: "denied" }));
    expect(html).toContain("You are not allowed to see the record.");
    expect(html).not.toContain("No audit entries yet.");
    expect(html).not.toContain("Ingest a file");
  });
  it("a 500 says unavailable and offers Try again", async () => {
    const html = await ledgerHtml(reply(500, { detail: "boom" }));
    expect(html).toContain("The record is unavailable right now.");
    expect(html).toContain("Try again");
    expect(html).not.toContain("No audit entries yet.");
    expect(html).not.toContain("Ingest a file");
  });
  it("an empty 200 says no entries yet and how to write the first receipt", async () => {
    const html = await ledgerHtml(reply(200, []));
    expect(AUDIT_EMPTY).toContain("No audit entries yet.");
    expect(html).toContain("No audit entries yet.");
    expect(html).toContain("Ingest a file");
    expect(html).toContain('href="/studio"');
    expect(html).not.toContain('href="/amend"');
    expect(html).not.toContain('href="/spaces"');
    expect(html).not.toContain("Loading…");
  });
  it("shows Loading while loading", () => {
    const html = renderToStaticMarkup(
      createElement(
        MemoryRouter,
        null,
        createElement(LedgerList, { state: { kind: "loading" }, onRetry: () => undefined }),
      ),
    );
    expect(html).toContain("Loading…");
    expect(html).not.toContain("No audit entries yet.");
    expect(html).not.toContain("Ingest a file");
  });
});

describe("check the record", () => {
  it("ok reads as a sentence", async () => {
    const html = await verifyHtml(reply(200, { ok: true, first_break: null, checked: 12 }));
    expect(html).toContain("Record intact: 12 entries checked.");
    expect(html).not.toContain("first_break");
  });
  it("first_break names the entry", async () => {
    const html = await verifyHtml(reply(200, { ok: false, first_break: 7, checked: 12 }));
    expect(html).toContain("The record changed at entry 7.");
  });
  it("a 503 says the service is not running", async () => {
    const html = await verifyHtml(reply(503, "cortex_unavailable"));
    expect(html).toContain("The record service is not running, so nothing was checked.");
  });
  it("a 403 says not allowed", async () => {
    expect(await verifyHtml(reply(403, "no"))).toContain("You are not allowed to check the record.");
  });
  it("a network failure says the check could not run", async () => {
    const html = await verifyHtml(async () => {
      throw new Error("offline");
    });
    expect(html).toContain("The check could not run. Try again.");
  });
});
