import { useSyncExternalStore } from "react";
import type { NetieSwitch } from "@/netie-bar/netie-bar.js";

/**
 * The app switcher in the top bar, for the rest of the page: what an answer needs to open Netie Crew,
 * and the light or dark that a person pinned here.
 */

let bar: NetieSwitch | null = null;
const listeners = new Set<() => void>();

function tell(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The ref of the element. It says "change" when its list came or changed. */
export function holdBar(el: HTMLElement | null): (() => void) | undefined {
  if (!el) return undefined;
  bar = el as NetieSwitch;
  el.addEventListener("change", tell);
  tell();
  return () => {
    el.removeEventListener("change", tell);
    if (bar === el) bar = null;
    tell();
  };
}

/** The address that gives this text to Netie Crew, from the list of apps. "" when there is no Crew in it. */
export function useJobAddress(text: string, ref: string): string {
  return useSyncExternalStore(
    subscribe,
    () => (text.trim() && ref ? (bar?.jobAddress?.(text, ref) ?? "") : ""),
    () => "",
  );
}

function watchLook(listener: () => void): () => void {
  const seen = new MutationObserver(listener);
  seen.observe(document.documentElement, { attributes: true, attributeFilter: ["data-look"] });
  return () => seen.disconnect();
}

/** "light" or "dark" while one is pinned (lib/look.ts), else undefined: the system decides. */
export function usePinnedLook(): string | undefined {
  return useSyncExternalStore(
    watchLook,
    () => document.documentElement.dataset.look,
    () => undefined,
  );
}
