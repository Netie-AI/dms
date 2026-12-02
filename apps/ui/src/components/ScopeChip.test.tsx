import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/context/AppContext", () => ({
  useApp: () => ({
    activeSpace: { id: "sp-fin", name: "Finance", source_count: 0, member_count: 1 },
    scopedSourceCount: null,
    setSourcePanelOpen: () => undefined,
  }),
}));

import { ScopeChip } from "./ScopeChip";

describe("ScopeChip", () => {
  it("does not render 0 sources while the count has not arrived", () => {
    const html = renderToStaticMarkup(createElement(ScopeChip));
    expect(html).toContain("data-testid=\"scope-chip\"");
    expect(html).toContain("Asking: Finance · … sources");
    expect(html).not.toMatch(/0 sources/);
    expect(html).toContain("aria-busy=\"true\"");
  });
});
