import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { TagConfirmView, type TagConfirmState } from "./TagConfirm";
import { CONSEQUENCE, confirmTag, previewTag } from "@/lib/tagPreview";

const DIGEST = "a".repeat(64);
const NAMES = ["Aisyah Rahman", "Lim Wei Ming", "Ravi Kumar"];
const WHERE = { spaceId: "sp-1", table: "branches", column: "manager_name" };

function view(state: TagConfirmState, rendered: boolean): string {
  return renderToStaticMarkup(
    createElement(TagConfirmView, {
      table: "branches",
      column: "manager_name",
      state,
      rendered,
      onConfirm: () => undefined,
      onCancel: () => undefined,
    }),
  );
}

function submitTag(html: string): string {
  const m = html.match(/<button[^>]*data-testid="tag-confirm-submit"[^>]*>/);
  expect(m).not.toBeNull();
  return m![0];
}

describe("TagConfirmView (124c)", () => {
  it("lists every value and the consequence, and keeps Confirm off until they render", () => {
    const html = view({ kind: "preview", values: NAMES, digest: DIGEST }, false);
    for (const name of NAMES) expect(html).toContain(name);
    expect(html).toContain(CONSEQUENCE);
    expect(html).toContain("All 3 stored values it would show:");
    expect(submitTag(html)).toMatch(/ disabled=""/);
  });

  it("enables Confirm once the values are on screen", () => {
    const html = view({ kind: "preview", values: NAMES, digest: DIGEST }, true);
    expect(submitTag(html)).not.toMatch(/ disabled=""/);
  });

  it("offers no bulk control: one column, no checkbox, no select-all", () => {
    const html = view({ kind: "preview", values: NAMES, digest: DIGEST }, true);
    expect(html).not.toContain('type="checkbox"');
    expect(html.toLowerCase()).not.toContain("select all");
    expect(html.match(/data-testid="tag-confirm-submit"/g)).toHaveLength(1);
  });

  it("shows a refusal as words only, with no value list and no Confirm", () => {
    const message =
      "branches.contact was not marked as not personal: its stored values include an email address. Fix or remove those values first.";
    const html = view({ kind: "refused", message }, false);
    expect(html).toContain("an email address");
    expect(html).not.toContain('data-testid="tag-confirm-values"');
    expect(html).not.toContain('data-testid="tag-confirm-submit"');
    expect(html).not.toContain(CONSEQUENCE);
  });

  it("holds Confirm off while the POST is in flight", () => {
    const html = view({ kind: "confirming", values: NAMES, digest: DIGEST }, true);
    expect(submitTag(html)).toMatch(/ disabled=""/);
  });
});

describe("tagPreview calls (124c)", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reads the preview and sends its digest back on confirm", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        if (url.includes("/preview?")) {
          return new Response(
            JSON.stringify({ column: "branches.manager_name", values: NAMES, digest: DIGEST }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }),
    );
    const got = await previewTag(WHERE);
    expect(got).toEqual({ kind: "preview", column: "branches.manager_name", values: NAMES, digest: DIGEST });
    expect(calls[0].url).toBe(
      "/api/v1/ontology/data/tags/non-personal/preview?space_id=sp-1&table=branches&column=manager_name",
    );
    expect(await confirmTag(WHERE, DIGEST)).toEqual({ kind: "tagged" });
    expect(calls[1].init?.method).toBe("POST");
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({
      space_id: "sp-1",
      table: "branches",
      column: "manager_name",
      digest: DIGEST,
    });
  });

  it("passes the server's refusal and the changed-sample message through", async () => {
    const refused = "branches.contact was not marked as not personal: its stored values include an email address.";
    const changed = "The stored values of branches.manager_name changed since you looked.";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url.includes("/preview?")
          ? new Response(JSON.stringify({ detail: { code: "tag_refused_personal", message: refused } }), { status: 409 })
          : new Response(JSON.stringify({ detail: { code: "tag_sample_changed", message: changed } }), { status: 409 }),
      ),
    );
    expect(await previewTag(WHERE)).toEqual({ kind: "refused", message: refused });
    expect(await confirmTag(WHERE, DIGEST)).toEqual({ kind: "refused", message: changed });
  });

  it("refuses a preview that carries no digest", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ values: NAMES }), { status: 200 })),
    );
    expect((await previewTag(WHERE)).kind).toBe("refused");
  });
});
