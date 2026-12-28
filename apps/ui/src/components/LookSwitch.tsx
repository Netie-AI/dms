import { useState } from "react";
import { applyLook, LOOK_LABEL, nextLook, storedLook, type Look } from "@/lib/look";

/** System, then light, then dark. One button, so the top bar stays one line on a phone. */
export function LookSwitch() {
  const [look, setLook] = useState<Look>(storedLook);
  const next = nextLook(look);
  return (
    <button
      type="button"
      data-testid="look-switch"
      data-look={look}
      onClick={() => {
        applyLook(next);
        setLook(next);
      }}
      aria-label={`${LOOK_LABEL[look]}. Switch to ${next}`}
      title={`${LOOK_LABEL[look]}. Switch to ${next}`}
      className="flex h-11 w-11 shrink-0 items-center justify-center border border-[var(--color-line)] text-[var(--color-ink-muted)] hover:text-[var(--color-ink)] lg:h-8 lg:w-8"
    >
      <svg aria-hidden="true" viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8">
        {look === "light" ? (
          <>
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.8 1.8M16.9 16.9l1.8 1.8M5.3 18.7l1.8-1.8M16.9 7.1l1.8-1.8" />
          </>
        ) : look === "dark" ? (
          <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z" />
        ) : (
          <>
            <circle cx="12" cy="12" r="8" />
            <path d="M12 4a8 8 0 0 1 0 16Z" fill="currentColor" stroke="none" />
          </>
        )}
      </svg>
    </button>
  );
}
