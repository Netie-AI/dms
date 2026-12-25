import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { TestProviderBadge, testProviderOf } from "./TestProviderBadge";

function html(envelope: object | null): string {
  return renderToStaticMarkup(createElement(TestProviderBadge, { envelope }));
}

describe("test provider badge", () => {
  it("names the mock stand-in in a visible badge", () => {
    const out = html({ badge: "L2_VALIDATED", served_provider: "mock", served_model: "claude-sonnet-5-5" });
    expect(out).toContain('data-testid="test-provider-badge"');
    expect(out).toContain("PROVIDER: mock");
    expect(out).toContain("fixture replay, not a model");
    expect(out).not.toContain("<details");
  });

  it("names the claude-cli stand-in", () => {
    const out = html({ served_provider: " Claude-CLI " });
    expect(out).toContain("PROVIDER: claude-cli");
    expect(out).toContain("never for customers");
  });

  it("renders nothing for a real provider, so production answers do not change", () => {
    for (const served_provider of ["anthropic", "groq", "google", "", "   ", null, undefined, 7]) {
      expect(html({ served_provider })).toBe("");
      expect(testProviderOf({ served_provider })).toBeNull();
    }
    expect(html(null)).toBe("");
  });
});
