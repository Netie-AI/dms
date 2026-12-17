import { describe, expect, it } from "vitest";
import {
  UNKNOWN_SPACE_NOTICE,
  parseStudioDeepLink,
  resolveStudioDeepLink,
  studioSpaceHref,
} from "./studioDeepLink";

describe("parseStudioDeepLink", () => {
  it("reads space and persona from the Studio query string", () => {
    expect(parseStudioDeepLink("?space=sp_abc&persona=aina_hq")).toEqual({
      spaceId: "sp_abc",
      personaId: "aina_hq",
    });
  });

  it("treats missing or blank params as absent, never as an error", () => {
    expect(parseStudioDeepLink("")).toEqual({ spaceId: null, personaId: null });
    expect(parseStudioDeepLink("?space=&persona=")).toEqual({
      spaceId: null,
      personaId: null,
    });
    expect(parseStudioDeepLink("space=sp_abc")).toEqual({
      spaceId: "sp_abc",
      personaId: null,
    });
  });
});

describe("resolveStudioDeepLink", () => {
  const granted = ["sp_pharmacy", "sp_dist"];

  it("selects a granted Space", () => {
    expect(resolveStudioDeepLink("sp_dist", granted)).toEqual({
      kind: "selected",
      spaceId: "sp_dist",
      notice: null,
    });
  });

  it("keeps the picker and a short notice when the Space is unknown or ungranted", () => {
    expect(resolveStudioDeepLink("sp_secret", granted)).toEqual({
      kind: "unknown",
      spaceId: null,
      notice: UNKNOWN_SPACE_NOTICE,
    });
    expect(UNKNOWN_SPACE_NOTICE).toMatch(/Pick one from the Space menu/);
    expect(UNKNOWN_SPACE_NOTICE.toLowerCase()).not.toContain("error");
  });

  it("does nothing when the URL has no space", () => {
    expect(resolveStudioDeepLink(null, granted)).toEqual({
      kind: "none",
      spaceId: null,
      notice: null,
    });
  });
});

describe("studioSpaceHref", () => {
  it("builds the Studio deep link the seeder prints", () => {
    expect(studioSpaceHref("https://studio.netie.ai/studio", "sp_1")).toBe(
      "https://studio.netie.ai/studio?space=sp_1",
    );
    expect(
      studioSpaceHref("https://studio.netie.ai/studio/", "sp_1", "nur_aisyah_hq"),
    ).toBe("https://studio.netie.ai/studio?space=sp_1&persona=nur_aisyah_hq");
  });
});
