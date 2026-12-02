import { useSyncExternalStore } from "react";

export type FeatureMap = Record<string, boolean>;

/**
 * SPA paths that exist only while a feature flag is the digit 1.
 * One map, so a nav link and the route agree.
 */
const OPTIONAL_PATHS: Record<string, string> = {
  "/insights": "insight_proof",
};

/**
 * Optional routes that 404 while their flag is off. Probe only when GET
 * /v1/features has landed and that key is true. A missing key is off: the
 * API map does not yet name sso, feedback, skills, or estate_catalog.
 */
export const FEATURE_SSO = "sso";
export const FEATURE_FEEDBACK = "feedback";
export const FEATURE_SKILLS = "skills";
export const FEATURE_ESTATE_CATALOG = "estate_catalog";

type Listener = () => void;

let current: FeatureMap | null = null;
let inflight: Promise<FeatureMap> | null = null;
const listeners = new Set<Listener>();

function asFeatureMap(body: unknown): FeatureMap {
  const out: FeatureMap = {};
  if (!body || typeof body !== "object") return out;
  for (const [key, value] of Object.entries(body as Record<string, unknown>)) {
    out[key] = value === true;
  }
  return out;
}

export function publishFeatures(next: FeatureMap): void {
  current = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function snapshot(): FeatureMap | null {
  return current;
}

export function useFeatures(): FeatureMap | null {
  return useSyncExternalStore(subscribe, snapshot, () => null);
}

/** True only after the features read has landed and that flag is on. */
export function useFeature(name: string): boolean {
  const features = useFeatures();
  return features?.[name] === true;
}

/** The flag a path needs, or null when the path is always available. */
export function featureForPath(path: string): string | null {
  return OPTIONAL_PATHS[path] ?? null;
}

/** Snapshot: true only when the map has loaded and that key is true. */
export function featureOn(name: string): boolean {
  return current?.[name] === true;
}

/**
 * One GET /api/v1/features for the tab. A miss or a non-object body is an
 * empty map (every flag off). Tests call resetFeatures between cases.
 */
export async function loadFeatures(signal?: AbortSignal): Promise<FeatureMap> {
  if (current) return current;
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const res = await fetch("/api/v1/features", { signal });
      const body = res.ok ? await res.json().catch(() => ({})) : {};
      const next = asFeatureMap(body);
      publishFeatures(next);
      return next;
    } catch (err) {
      if (signal?.aborted || (err instanceof DOMException && err.name === "AbortError")) {
        throw err;
      }
      const empty: FeatureMap = {};
      publishFeatures(empty);
      return empty;
    } finally {
      inflight = null;
    }
  })();
  return inflight;
}

/** Test seam: drop the cached map so the next loadFeatures hits the network. */
export function resetFeatures(): void {
  current = null;
  inflight = null;
}
