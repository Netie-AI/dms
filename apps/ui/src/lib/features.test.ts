import { afterEach, describe, expect, it, vi } from "vitest";
import {
  FEATURE_FEEDBACK,
  FEATURE_SSO,
  featureOn,
  loadFeatures,
  publishFeatures,
  resetFeatures,
} from "@/lib/features";

afterEach(() => {
  resetFeatures();
  vi.unstubAllGlobals();
});

describe("loadFeatures", () => {
  it("treats a missing key as off", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ready_guide: false }), { status: 200 })),
    );
    const map = await loadFeatures();
    expect(map[FEATURE_SSO]).toBeUndefined();
    expect(featureOn(FEATURE_SSO)).toBe(false);
    expect(featureOn(FEATURE_FEEDBACK)).toBe(false);
  });

  it("is true only for the JSON boolean true", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ sso: true, feedback: "1", skills: 1 }), { status: 200 }),
      ),
    );
    const map = await loadFeatures();
    expect(map.sso).toBe(true);
    expect(map.feedback).toBe(false);
    expect(map.skills).toBe(false);
    expect(featureOn(FEATURE_SSO)).toBe(true);
  });

  it("does not refetch after a map has landed", async () => {
    const fetchMock = vi.fn(
      async () => new Response(JSON.stringify({ sso: true }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await loadFeatures();
    await loadFeatures();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("empty map on a failed read, so probes stay off", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 500 })));
    const map = await loadFeatures();
    expect(map).toEqual({});
    expect(featureOn(FEATURE_SSO)).toBe(false);
  });
});

describe("publishFeatures", () => {
  it("lets a later map turn a probe on", () => {
    publishFeatures({ sso: false });
    expect(featureOn(FEATURE_SSO)).toBe(false);
    publishFeatures({ sso: true });
    expect(featureOn(FEATURE_SSO)).toBe(true);
  });
});
