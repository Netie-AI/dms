import { createElement } from "react";

/**
 * Top left: the place of the Netie app switcher (crew issue #13). Another session delivers the
 * custom element <netie-switch>. Until that element is defined, the Netie tile and "DMS" inside it
 * show, so the corner is never empty; once defined, the element draws itself and may use these
 * children as its own label. DMS does not load or define it.
 */
export function AppSwitchSlot() {
  return createElement(
    "netie-switch",
    { app: "dms", "data-testid": "netie-switch", class: "netie-switch" },
    <span className="flex h-11 shrink-0 items-center gap-2 pr-1 lg:h-8" data-testid="netie-switch-fallback">
      <svg aria-hidden="true" viewBox="0 0 512 512" className="h-6 w-6 shrink-0 rounded-[var(--r-control)]">
        <rect width="512" height="512" fill="var(--fill)" />
        <path
          d="M176 352V160h44v34c16-26 42-40 74-40 50 0 82 32 82 90v108h-46V252c0-36-17-56-48-56-36 0-60 26-60 68v88z"
          fill="var(--on-fill)"
        />
      </svg>
      <span className="text-sm font-medium text-[var(--color-ink)]">
        <span className="sr-only">Netie </span>DMS
      </span>
    </span>,
  );
}
