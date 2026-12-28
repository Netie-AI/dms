import { useRef } from "react";
import { NavLink } from "react-router-dom";
import { NavIcon } from "@/components/NavIcon";
import { useSession } from "@/components/SignInGate";
import { useApp, useNavCollapsed } from "@/context/AppContext";
import { featureForPath, useFeatures } from "@/lib/features";
import { navIdsForMode } from "@/lib/productMode";
import { MORE_BUTTON, phoneNavTarget, useFocusHandoff } from "@/lib/useFocusHandoff";
import { useModalFocus } from "@/lib/useModalFocus";
import { isLgNow, useIsLg } from "@/lib/viewport";
import type { AppRole, NavId } from "@/lib/types";

export type NavItem = { id: NavId; label: string; to: string; hint: string };

/**
 * Grouped by the question the user is holding, not by the module that serves it.
 * Ten surfaces in one flat list reads as a settings menu; four groups of two or
 * three reads as a product with a shape.
 */
export const NAV_GROUPS: { title: string; items: NavItem[] }[] = [
  {
    title: "Ask",
    items: [
      {
        id: "business",
        label: "Business",
        to: "/business",
       
        hint: "What needs you this week",
      },
      { id: "chat", label: "Chat", to: "/", hint: "Ask about your data" },
      {
        id: "context",
        label: "Context",
        to: "/context",
       
        hint: "What the AI knows about your business",
      },
    ],
  },
  {
    title: "Data",
    items: [
      { id: "spaces", label: "Spaces", to: "/spaces", hint: "What a question can see" },
      {
        id: "library",
        label: "Library",
        to: "/library",
       
        hint: "Every source and where it lives",
      },
      {
        id: "studio",
        label: "Studio",
        to: "/studio",
       
        hint: "Add files and databases",
      },
      {
        id: "ontology",
        label: "Ontology",
        to: "/ontology",
       
        hint: "The names, links and measures answers use",
      },
    ],
  },
  {
    title: "Govern",
    items: [
      {
        id: "amend",
        label: "Amend",
        to: "/amend",
       
        hint: "Propose and confirm a change",
      },
      {
        id: "audit",
        label: "Audit",
        to: "/audit",
       
        hint: "The record of what ran, and a check of it",
      },
      { id: "trust", label: "Trust", to: "/trust", hint: "How often answers were right" },
      { id: "rules", label: "Company rules", to: "/rules", hint: "Rules from your Word and PDF files" },
    ],
  },
  {
    title: "Operate",
    items: [
      { id: "runs", label: "Runs", to: "/runs", hint: "Progress of imports and questions" },
      {
        id: "admin",
        label: "Admin",
        to: "/admin",
       
        hint: "People and access",
      },
    ],
  },
];

export const ADMIN_ONLY: NavId[] = ["admin"];
const ROLES: AppRole[] = ["viewer", "steward", "admin"];

function linkClass(isActive: boolean): string {
  return `block px-3 py-1.5 text-sm font-medium max-lg:flex max-lg:min-h-11 max-lg:items-center ${
    isActive
      ? "border-l-2 border-[var(--color-accent)] bg-[var(--color-accent-soft)] text-[var(--color-ink)]"
      : "border-l-2 border-transparent text-[var(--color-ink-muted)] hover:bg-[var(--color-paper-2)] hover:text-[var(--color-ink)]"
  }`;
}

// One box, two roles: the docked column at lg, the fixed drawer below it.
const SHELL =
  "flex w-52 shrink-0 flex-col overflow-y-auto border-r border-[var(--color-line)] bg-[var(--color-panel)] max-lg:fixed max-lg:top-12 max-lg:bottom-0 max-lg:left-0 max-lg:z-40";

export function LeftNav() {
  const { role, setRole, productMode, closeNavDrawer } = useApp();
  const session = useSession();
  const navCollapsed = useNavCollapsed();
  const features = useFeatures();
  const allowed = navIdsForMode(productMode);
  const visible = NAV_GROUPS.map((g) => ({
    ...g,
    items: g.items.filter((i) => {
      const feature = featureForPath(i.to);
      if (feature && features?.[feature] !== true) return false;
      // The admin page lists the whole company, so it is closed to signed-in people.
      if (session && ADMIN_ONLY.includes(i.id)) return false;
      return (
        (!ADMIN_ONLY.includes(i.id) || role === "admin") &&
        (allowed == null || allowed.has(i.id))
      );
    }),
  })).filter((g) => g.items.length);

  // Below lg the open nav is a modal drawer.
  const isLg = useIsLg();
  const drawer = useRef<HTMLDivElement | null>(null);
  useModalFocus(
    !navCollapsed && !isLg,
    drawer,
    closeNavDrawer,
    MORE_BUTTON,
  );
  // The drawer (div > nav) and the docked nav (a lone nav) are different nodes: a focused link does
  // not survive the swap, so it is handed to the same page's link on the other side.
  useFocusHandoff((lost) => {
    if (!lost.closest("#primary-nav")) return null;
    const href = lost.getAttribute("href");
    if (!isLgNow()) return phoneNavTarget(href);
    const links = [...document.querySelectorAll<HTMLElement>("nav#primary-nav a[href]")];
    return links.find((a) => a.getAttribute("href") === href) ?? links[0] ?? null;
  });

  if (navCollapsed) {
    return (
      <nav
        id="primary-nav"
        aria-label="Primary"
        data-testid="left-nav"
        className="flex w-[4.75rem] shrink-0 flex-col items-center gap-1 overflow-y-auto border-r border-[var(--color-line)] bg-[var(--color-panel)] py-3 max-lg:hidden"
      >
        {visible.map((group, gi) => (
          <div key={group.title} className="flex w-full flex-col items-center gap-1">
            {gi > 0 && <span className="my-1 h-px w-8 bg-[var(--color-line)]" aria-hidden />}
            {group.items.map((item) => (
              <NavLink
                key={item.id}
                to={item.to}
                end={item.to === "/"}
                title={item.hint}
                className={({ isActive }) =>
                  `flex min-h-[3.25rem] w-full flex-col items-center justify-center gap-0.5 border-l-2 pr-0.5 text-xs font-medium ${
                    isActive
                      ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)] text-[var(--color-accent)]"
                      : "border-transparent text-[var(--color-ink-muted)] hover:bg-[var(--color-paper-2)] hover:text-[var(--color-ink)]"
                  }`
                }
              >
                <NavIcon id={item.id} />
                <span>{item.label}</span>
              </NavLink>
            ))}
          </div>
        ))}
      </nav>
    );
  }

  const content = (
    <>
      <div className="border-b border-[var(--color-line)] px-4 py-4">
        <p className="font-[family-name:var(--font-display)] text-xl font-semibold tracking-tight text-[var(--color-ink)]">
          netie
        </p>
        <p className="mt-0.5 text-[11px] font-medium uppercase tracking-[0.14em] text-[var(--color-ink-muted)]">
          DMS
        </p>
        <p className="mt-1 text-[10px] text-[var(--color-accent)]">
          {productMode === "cream" ? "Ask mode" : "Operate mode"}
        </p>
      </div>
      <div className="flex flex-1 flex-col gap-3 p-2">
        {visible.map((group) => (
          <div key={group.title}>
            <p className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-[0.16em] text-[var(--color-ink-muted)]">
              {group.title}
            </p>
            <ul className="flex flex-col gap-0.5">
              {group.items.map((item) => (
                <li key={item.id}>
                  <NavLink
                    to={item.to}
                    end={item.to === "/"}
                    title={item.hint}
                    onClick={closeNavDrawer}
                    className={({ isActive }) => linkClass(isActive)}
                  >
                    {item.label}
                  </NavLink>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      {productMode === "graphite" && (
        <div className="border-t border-[var(--color-line)] px-3 py-2 lg:hidden">
          <label className="sr-only" htmlFor="nav-role-switcher">
            Role
          </label>
          <select
            id="nav-role-switcher"
            aria-label="Role"
            value={role}
            onChange={(e) => setRole(e.target.value as AppRole)}
            className="h-11 w-full border border-[var(--color-line)] bg-transparent px-2 text-sm capitalize"
          >
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
          {role !== "admin" && (
            <p className="mt-2 text-[10px] leading-snug text-[var(--color-ink-muted)]">
              Admin is hidden for the {role} role.
            </p>
          )}
        </div>
      )}
      {productMode === "graphite" && role !== "admin" && (
        <p className="hidden border-t border-[var(--color-line)] px-3 py-2 text-[10px] leading-snug text-[var(--color-ink-muted)] lg:block">
          Admin is hidden for the {role} role.
        </p>
      )}
      {session && (
        <div data-testid="nav-session" className="border-t border-[var(--color-line)] px-3 py-2 lg:hidden">
          <p className="truncate text-xs text-[var(--color-ink-muted)]">Signed in as {session.user.email}</p>
          <button
            type="button"
            onClick={session.signOut}
            className="mt-2 h-11 w-full border border-[var(--color-line)] text-sm text-[var(--color-ink)]"
          >
            Sign out
          </button>
        </div>
      )}
    </>
  );

  return (
    <>
      <button
        type="button"
        data-testid="left-nav-backdrop"
        aria-label="Dismiss menu"
        className="fixed inset-0 top-12 z-30 bg-black/40 lg:hidden"
        onClick={closeNavDrawer}
      />
      {/* Below lg the open nav is a modal dialog around the Primary landmark (role=dialog is not a
          permitted role on <nav>). At lg it is the docked landmark alone, no wrapper, no role. */}
      {isLg ? (
        <nav
          id="primary-nav"
          aria-label="Primary"
          data-testid="left-nav"
          className={SHELL}
        >
          {content}
        </nav>
      ) : (
        <div
          ref={drawer}
          id="primary-nav"
          role="dialog"
          aria-modal="true"
          aria-label="Primary navigation"
          data-testid="left-nav"
          className={SHELL}
        >
          <nav aria-label="Primary" className="flex flex-1 flex-col">
            {content}
          </nav>
        </div>
      )}
    </>
  );
}
