import { NavLink, useLocation } from "react-router-dom";
import { NAV_GROUPS } from "@/components/LeftNav";
import { NavIcon } from "@/components/NavIcon";
import { useApp, useNavCollapsed } from "@/context/AppContext";
import { featureForPath, useFeatures } from "@/lib/features";
import { navIdsForMode } from "@/lib/productMode";
import type { NavId } from "@/lib/types";
import { useIsLg } from "@/lib/viewport";

/**
 * Phone navigation (IPHONE-PWA-02). The hamburger sits top-left, the hardest
 * spot for a right thumb on a tall phone. The surfaces a person switches
 * between most sit here instead, in the bottom thumb zone; everything else
 * stays one tap away behind More, which opens the same drawer.
 */
const TABS: Record<"cream" | "graphite", NavId[]> = {
  cream: ["chat", "library", "spaces", "trust"],
  graphite: ["chat", "library", "studio", "ontology"],
};
/** With the business page on, it leads; the last two tabs move behind More. */
const WITH_BUSINESS: NavId[] = ["business", "chat", "context", "library"];

const ITEMS = NAV_GROUPS.flatMap((g) => g.items);

const cell =
  "flex min-h-[3.25rem] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 border-t-2 px-1 pt-1.5 pb-1";
const label = "max-w-full truncate text-[11px] font-semibold tracking-wide";
const idle = "border-transparent text-[var(--color-ink-muted)]";
const active = "border-[var(--color-accent)] text-[var(--color-accent)]";

export function TabBar({ inert }: { inert: boolean }) {
  const isLg = useIsLg();
  const features = useFeatures();
  const { pathname } = useLocation();
  const { productMode, toggleNav } = useApp();
  const navCollapsed = useNavCollapsed();
  if (isLg) return null;

  const allowed = navIdsForMode(productMode);
  const on = (to: string) => {
    const feature = featureForPath(to);
    return feature === null || features?.[feature] === true;
  };
  const ids = features?.business_view ? WITH_BUSINESS : TABS[productMode];
  const tabs = ids.map((id) => ITEMS.find((i) => i.id === id)!).filter((i) => on(i.to));
  const tabIds = new Set<string>(tabs.map((t) => t.id));
  const hasMore = ITEMS.some((i) => !tabIds.has(i.id) && on(i.to) && (allowed == null || allowed.has(i.id)));

  return (
    <nav
      aria-label="Tabs"
      data-testid="tab-bar"
      // An open drawer or Sources sheet is modal: what sits behind it takes no focus or taps.
      inert={inert}
      aria-hidden={inert || undefined}
      className="flex shrink-0 border-t border-[var(--color-line)] bg-[var(--color-panel)]"
    >
      {tabs.map((t) => (
        <NavLink
          key={t.id}
          to={t.to}
          end={t.to === "/"}
          className={({ isActive }) => `${cell} ${isActive ? active : idle}`}
        >
          <NavIcon id={t.id} />
          <span className={label}>{t.label}</span>
        </NavLink>
      ))}
      {hasMore && (
        <button
          type="button"
          onClick={toggleNav}
          aria-label="More pages"
          aria-controls="primary-nav"
          aria-expanded={!navCollapsed}
          // A page that is not a tab lives behind More; show where the user is.
          className={`${cell} ${tabs.some((t) => t.to === pathname) ? idle : active}`}
        >
          <NavIcon id="more" />
          <span className={label}>More</span>
        </button>
      )}
    </nav>
  );
}
