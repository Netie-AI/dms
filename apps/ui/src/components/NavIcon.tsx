import type { ReactNode } from "react";
import type { NavId } from "@/lib/types";

/** One drawn icon per destination. The phone tabs and the desktop rail use the same set. */
const stroke = {
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.6,
  strokeLinecap: "round",
  strokeLinejoin: "round",
} as const;

const ICONS: Record<NavId | "more", ReactNode> = {
  business: <path d="M4 20h16M6 20V11M11 20V5M16 20v-7M20 20V9" {...stroke} />,
  context: (
    <path d="M12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6M12 9V4M14.6 13.5l4.4 2.5M9.4 13.5L5 16" {...stroke} />
  ),
  chat: <path d="M4 5h16v11H9l-5 4z" {...stroke} />,
  library: <path d="M4 6h16M4 12h16M4 18h16M8 3v6M14 9v6M10 15v6" {...stroke} />,
  spaces: <path d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z" {...stroke} />,
  trust: <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6zM8.5 12l2.5 2.5 4.5-5" {...stroke} />,
  studio: <path d="M12 16V4M7 9l5-5 5 5M4 20h16" {...stroke} />,
  ontology: (
    <path
      d="M6 6m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0M18 6m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0M12 18m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0M8.5 6h7M7.2 8.2l3.6 7.6M16.8 8.2l-3.6 7.6"
      {...stroke}
    />
  ),
  amend: <path d="M4 20h4L19 9l-4-4L4 16zM13 7l4 4" {...stroke} />,
  audit: <path d="M6 3h9l4 4v14H6zM9 9h5M9 13h6M9 17h4" {...stroke} />,
  rules: <path d="M6 3h12v18H6zM9 8h6M9 12h6M9 16l1.5 1.5L14 14" {...stroke} />,
  runs: <path d="M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M12 7v5l3.5 2" {...stroke} />,
  admin: (
    <path
      d="M9 5a3 3 0 1 0 0 6a3 3 0 1 0 0-6M3 20c0-3.5 2.5-5.5 6-5.5s6 2 6 5.5M16 5.5a3 3 0 0 1 0 5M17.5 14.8c2.2.6 3.5 2.4 3.5 5.2"
      {...stroke}
    />
  ),
  more: <path d="M5 12h.01M12 12h.01M19 12h.01" {...stroke} strokeWidth={3} />,
};

export function NavIcon({ id, size = 22 }: { id: NavId | "more"; size?: number }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden>
      {ICONS[id]}
    </svg>
  );
}
