import { createElement, useEffect } from "react";
import { useFeature } from "@/lib/features";
import { holdBar, usePinnedLook } from "@/lib/netieBar";

/**
 * Top left: the tile that every Netie app has, with the other apps of this install behind it. The
 * element <netie-switch> comes from Netie Crew (src/netie-bar) and is loaded only when the server
 * has a list of apps (DMS_SUITE_FILE). It reads the list from DMS itself. Without a list, or with
 * DMS alone in it, the Netie tile and "DMS" inside it stand there. A phone shows the tile alone, as
 * Netie Crew does: its top bar has no room for more.
 */
export function AppSwitchSlot() {
  const on = useFeature("suite");
  const look = usePinnedLook();
  useEffect(() => {
    if (on) import("@/netie-bar/netie-bar.js").catch(() => undefined); // the tile inside stays
  }, [on]);
  return createElement(
    "netie-switch",
    {
      ref: holdBar,
      here: "dms",
      name: "DMS",
      src: on ? "/api/v1/suite" : undefined,
      look,
      "data-testid": "netie-switch",
      class: "netie-switch shrink-0",
    },
    // As wide as the element with its arrow, so nothing beside it moves when the list comes.
    <span className="flex h-11 shrink-0 items-center lg:h-8 lg:pr-5" data-testid="netie-switch-fallback">
      <svg aria-hidden="true" viewBox="0 0 512 512" className="h-7 w-7 shrink-0">
        <rect width="512" height="512" fill="var(--fill)" />
        <path
          d="M176 352V160h44v34c16-26 42-40 74-40 50 0 82 32 82 90v108h-46V252c0-36-17-56-48-56-36 0-60 26-60 68v88z"
          fill="var(--on-fill)"
        />
      </svg>
      <span className="ml-2.5 text-base font-medium tracking-[-0.01em] text-[var(--color-ink)] max-lg:sr-only">
        <span className="sr-only">Netie </span>DMS
      </span>
    </span>,
  );
}
