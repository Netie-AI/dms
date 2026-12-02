import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { NAV_GROUPS, NavGlyph, type NavItem } from "@/components/LeftNav";
import type { NavId } from "@/lib/types";

function items(): NavItem[] {
  return NAV_GROUPS.flatMap((g) => g.items);
}

describe("LeftNav destinations", () => {
  it("every item has a visible name, not a one-letter chip", () => {
    for (const item of items()) {
      expect(item.label.length).toBeGreaterThan(1);
      expect(item.label).not.toMatch(/^[A-Z][a-z]?$/);
      expect("short" in item).toBe(false);
    }
  });

  it("every destination has one original stroke glyph", () => {
    const ids = items().map((i) => i.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const item of items()) {
      const html = renderToStaticMarkup(createElement(NavGlyph, { id: item.id as NavId }));
      expect(html).toContain("<svg");
      expect(html).toContain('aria-hidden="true"');
      expect(html).toContain("<path");
    }
  });

  it("keeps the destination order Chat through Admin", () => {
    expect(items().map((i) => i.id)).toEqual([
      "chat",
      "spaces",
      "library",
      "studio",
      "ontology",
      "amend",
      "audit",
      "trust",
      "runs",
      "admin",
    ]);
  });
});
