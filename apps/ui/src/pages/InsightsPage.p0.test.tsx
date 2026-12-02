import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { InsightsPageView, replayOutcome, type InsightsView } from "@/pages/InsightsPage";
import { replayPin, type PinSummary } from "@/lib/insightProof";

const PIN: PinSummary = {
  asset_id: "pin_1",
  space_id: null,
  insight_id: "ins_1",
  measure: "revenue",
  dimension: "region",
  kind: "concentration",
  headline: "North is 60% of revenue",
  expected_result_hash: "abc",
  approved_at: "2026-11-01",
  approved_by: "steward",
  ledger_entry_id: "led_1",
};

function ready(over: Partial<Extract<InsightsView, { kind: "ready" }>>): InsightsView {
  return { kind: "ready", items: [], pins: [], replays: {}, approvals: {}, ...over };
}

function render(view: InsightsView): string {
  return renderToStaticMarkup(
    createElement(MemoryRouter, null, createElement(InsightsPageView, { view })),
  );
}

function fakeFetch(status: number, body: unknown) {
  return async () => new Response(JSON.stringify(body), { status });
}

describe("insights page P0s", () => {
  it("a failed pin list says it could not load and offers Try again, not No pins yet", () => {
    const html = render(ready({ pins: [], pinsError: true }));
    expect(html).toContain("Could not load approved numbers.");
    expect(html).toContain("Try again");
    expect(html).not.toContain("No pins yet.");
    expect(html).not.toContain("Approve a proven insight");
  });

  it("an empty successful pin list shows No pins yet and how to pin", () => {
    const html = render(ready({ pins: [], pinsError: false }));
    expect(html).toContain("No pins yet.");
    expect(html).toContain("Approve a proven insight");
    expect(html).not.toContain("Could not load approved numbers.");
  });

  it("a refused replay shows a plain sentence next to the pin", async () => {
    const got = await replayPin("pin_1", fakeFetch(409, { code: "pin_withheld" }));
    const { state } = replayOutcome(got);
    const html = render(ready({ pins: [PIN], replayStates: { pin_1: state } }));
    expect(html).toContain("This replay could not be completed.");
    expect(html).toContain("Replay now");
    expect(html).not.toContain("HTTP");
  });

  it("the replay button is disabled and says Replaying while it runs", () => {
    const html = render(ready({ pins: [PIN], replayStates: { pin_1: { running: true } } }));
    expect(html).toContain("Replaying…");
    expect(html).not.toContain("Replay now");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*data-testid="pin-replay"|<button[^>]*data-testid="pin-replay"[^>]*disabled=""/);
  });

  it("an unchanged replay says Unchanged; a changed one names only the labels returned", () => {
    const env = { text: "t", badge: "verified", abstained: false, rows: [], sql_used: null };
    const same = replayOutcome({
      ok: true,
      body: { envelope: env, proof: { verdict: "unchanged" }, verdict: "unchanged", asset_id: "pin_1" },
    } as never);
    expect(same.state).toEqual({ running: false, outcome: "Unchanged" });
    const changed = replayOutcome({
      ok: true,
      body: {
        envelope: env,
        verdict: "changed",
        asset_id: "pin_1",
        proof: {
          verdict: "changed",
          drift: {
            labels_changed: ["North"],
            labels_added: [],
            labels_removed: ["East"],
          },
        },
      },
    } as never);
    expect(changed.state).toEqual({ running: false, outcome: "Changed: North, East" });
    const html = render(ready({ pins: [PIN], replayStates: { pin_1: changed.state } }));
    expect(html).toContain("Changed: North, East");
  });
});
