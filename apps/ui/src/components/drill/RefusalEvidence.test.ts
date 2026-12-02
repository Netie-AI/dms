import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_REFUSAL_EVIDENCE } from "@/lib/proofPathFixtures";
import { RefusalEvidence } from "./RefusalEvidence";

describe("RefusalEvidence", () => {
  it("lists each API sentence with its counts", () => {
    const html = renderToStaticMarkup(
      createElement(RefusalEvidence, { items: FAKE_REFUSAL_EVIDENCE }),
    );
    expect(html).toContain('data-testid="refusal-evidence"');
    expect(html).toContain("596 of 7,433 rows point at a missing location");
  });

  it("renders nothing when the API sent no evidence", () => {
    expect(renderToStaticMarkup(createElement(RefusalEvidence, { items: [] }))).toBe("");
  });
});
