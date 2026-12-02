import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_ASK_STAGES } from "@/lib/proofPathFixtures";
import { PathView } from "./PathView";

describe("PathView", () => {
  it("renders the compact step list from stage events", () => {
    const html = renderToStaticMarkup(createElement(PathView, { events: FAKE_ASK_STAGES }));
    expect(html).toContain('data-testid="answer-path"');
    expect(html).toContain("understood the question");
    expect(html).toContain("picked sources");
    expect(html).toContain("wrote the query");
    expect(html).toContain("checked it");
    expect(html).toContain("ran it");
    expect(html).toContain("checked the result");
    expect(html).not.toContain("react-flow");
  });

  it("renders nothing when there are no events", () => {
    expect(renderToStaticMarkup(createElement(PathView, { events: [] }))).toBe("");
  });
});
