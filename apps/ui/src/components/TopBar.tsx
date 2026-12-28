import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { AppSwitchSlot } from "@/components/AppSwitchSlot";
import { LookSwitch } from "@/components/LookSwitch";
import { NavIcon } from "@/components/NavIcon";
import { useSession } from "@/components/SignInGate";
import { useApp, useNavCollapsed } from "@/context/AppContext";
import { ceoSafeHref, type ProductMode } from "@/lib/productMode";
import { emitGuide } from "@/lib/studioGuide";
import { phoneNavTarget, useFocusHandoff } from "@/lib/useFocusHandoff";
import type { AppRole } from "@/lib/types";

const ROLES: AppRole[] = ["viewer", "steward", "admin"];
const MENU_ITEM =
  "block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)] max-lg:min-h-11";

/** The connector panel lives only on Studio, which Ask (cream) mode hides, so no item there. */
export function connectMenuItem(mode: ProductMode): { label: string; to: string } | null {
  if (mode === "cream") return null;
  return { label: "Connect where your data lives (Excel, database)", to: "/studio#connector" };
}

export function TopBar({ inert = false }: { inert?: boolean }) {
  const {
    toggleNav,
    spaces,
    activeSpaceId,
    setActiveSpaceId,
    role,
    setRole,
    apiOnline,
    productMode,
    setProductMode,
  } = useApp();
  const session = useSession();
  const navCollapsed = useNavCollapsed();
  // The sidebar toggle is display:none below lg; a focused one goes to the phone's More button.
  const toggle = useRef<HTMLButtonElement | null>(null);
  useFocusHandoff((lost) => (lost === toggle.current ? phoneNavTarget(null) : null));
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [newOpen, setNewOpen] = useState(false);
  const newMenu = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!newOpen) return;
    const dismiss = (e: KeyboardEvent | PointerEvent) => {
      const outside = !newMenu.current?.contains(e.target as Node);
      if (e instanceof KeyboardEvent ? e.key === "Escape" : outside) setNewOpen(false);
    };
    window.addEventListener("keydown", dismiss);
    window.addEventListener("pointerdown", dismiss);
    return () => {
      window.removeEventListener("keydown", dismiss);
      window.removeEventListener("pointerdown", dismiss);
    };
  }, [newOpen]);
  const connectItem = connectMenuItem(productMode);
  const nextMode = productMode === "cream" ? "graphite" : "cream";

  return (
    <header
      // An open drawer or Sources sheet is modal: the top bar behind it takes no focus or taps.
      inert={inert}
      className="relative z-40 flex h-12 max-lg:short:h-[45px] min-w-0 shrink-0 items-center gap-2 max-[359px]:gap-1 overflow-visible border-b border-[var(--color-line-soft)] bg-[var(--color-panel)] px-2 lg:gap-3 lg:px-3">
      <AppSwitchSlot />
      <button
        ref={toggle}
        type="button"
        onClick={toggleNav}
        className="hidden h-8 w-8 shrink-0 items-center justify-center border border-[var(--color-line)] lg:flex text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
        aria-label="Toggle sidebar"
        aria-expanded={!navCollapsed}
        aria-controls="primary-nav"
      >
        <span className="block h-3 w-3.5 border-y border-[var(--color-ink)] border-opacity-70" />
      </button>

      <label className="sr-only" htmlFor="space-switcher">
        Space
      </label>
      <select
        id="space-switcher"
        data-tour="space"
        value={activeSpaceId ?? ""}
        onChange={(e) =>
          setActiveSpaceId(e.target.value === "" ? null : e.target.value)
        }
        className="h-11 min-w-[4.5rem] flex-1 lg:h-8 border border-[var(--color-line)] bg-transparent px-2 text-sm lg:max-w-[12rem] lg:flex-none"
      >
        <option value="">Company-wide</option>
        {spaces.map((s) => (
          <option key={s.id} value={s.id}>
            Space: {s.name}
          </option>
        ))}
      </select>

      <div ref={newMenu} className="relative shrink-0">
        <button
          type="button"
          data-testid="topbar-new"
          onClick={() => setNewOpen((o) => !o)}
          // One green button on a screen (crew issue #13): the page's own action keeps the fill.
          className="h-11 shrink-0 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 lg:h-8 text-sm font-medium text-[var(--color-ink)] hover:bg-[var(--color-paper-2)]"
          aria-expanded={newOpen}
          aria-haspopup="menu"
        >
          <span className="lg:hidden">New</span>
          <span className="hidden lg:inline">+ New</span>
        </button>
        {newOpen && (
          <div
            data-testid="topbar-new-menu"
            className="absolute top-full z-50 mt-1 w-max min-w-[13rem] max-w-[calc(100vw-1rem)] border border-[var(--color-line)] bg-[var(--color-panel)] py-1 shadow-[var(--shade-3)] max-lg:right-0 max-lg:left-auto lg:left-0"
          >
            <button
              type="button"
              className={MENU_ITEM}
              onClick={() => {
                setNewOpen(false);
                navigate(ceoSafeHref(productMode, "/studio"));
              }}
            >
              {productMode === "cream" ? "Open Library" : "Upload source"}
            </button>
            {productMode === "graphite" && (
              <button
                type="button"
                className={MENU_ITEM}
                onClick={() => {
                  setNewOpen(false);
                  navigate("/amend");
                }}
              >
                New amend proposal
              </button>
            )}
            <button
              type="button"
              className={MENU_ITEM}
              onClick={() => {
                setNewOpen(false);
                navigate("/spaces");
              }}
            >
              New Space
            </button>
            <button
              type="button"
              className={MENU_ITEM}
              onClick={() => {
                setNewOpen(false);
                navigate("/", { state: { deliverable: "app" } });
              }}
            >
              Create app
            </button>
            <button
              type="button"
              className={MENU_ITEM}
              onClick={() => {
                setNewOpen(false);
                navigate("/", { state: { deliverable: "doc" } });
              }}
            >
              Create doc
            </button>
            <button
              type="button"
              className={MENU_ITEM}
              onClick={() => {
                setNewOpen(false);
                navigate("/", { state: { deliverable: "slides" } });
              }}
            >
              Create slides
            </button>
            {connectItem && (
              <button
                type="button"
                className={MENU_ITEM}
                onClick={() => {
                  setNewOpen(false);
                  navigate(connectItem.to);
                }}
              >
                {connectItem.label}
              </button>
            )}
            {!session && (
              <button
                type="button"
                className={MENU_ITEM}
                onClick={() => {
                  setNewOpen(false);
                  navigate("/admin");
                }}
              >
                Settings
              </button>
            )}
          </div>
        )}
      </div>

      <Link
        to="/spaces"
        className="hidden h-8 shrink-0 items-center border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-2.5 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] lg:flex"
        title="Manage Spaces: sources and members"
        aria-label="Manage Spaces"
      >
        <span className="lg:hidden">Spaces</span>
        <span className="hidden lg:inline">Manage</span>
      </Link>

      <Link
        to="/library"
        className="hidden h-8 shrink-0 items-center gap-1.5 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-2.5 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] lg:flex"
        title="Every source and what is in it"
        aria-label="Open Database Library"
      >
        <NavIcon id="library" size={16} />
        <span className="hidden sm:inline">Library</span>
      </Link>

      {productMode === "graphite" || pathname === "/studio" ? (
        <button
          type="button"
          data-testid="studio-guide-replay"
          className="flex h-11 shrink-0 items-center border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-2.5 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] lg:h-8"
          aria-label="Replay Studio guide"
          title="Replay the Studio intro and tour"
          onClick={() => {
            emitGuide("intro");
            if (pathname !== "/studio") navigate("/studio");
          }}
        >
          Guide
        </button>
      ) : null}

      <div className="mx-auto hidden flex-1 lg:block" />

      <span
        className={`hidden text-xs lg:inline ${
          apiOnline === true
            ? "text-[var(--color-badge-ok)]"
            : apiOnline === false
              ? "text-[var(--color-danger)]"
              : "text-[var(--color-ink-muted)]"
        }`}
      >
        {apiOnline === true ? "Connected" : apiOnline === false ? "Offline" : "Connecting…"}
      </span>

      <span className="hidden text-xs uppercase tracking-[0.12em] text-[var(--color-ink-muted)] lg:inline">
        {productMode === "cream" ? "Ask" : "Operate"}
      </span>

      {session && (
        <span className="hidden shrink-0 items-center gap-2 lg:flex">
          <span
            data-testid="signed-in-as"
            className="max-w-[14rem] truncate text-xs text-[var(--color-ink-muted)]"
            title={`Signed in as ${session.user.email}`}
          >
            {session.user.email}
          </span>
          <button
            type="button"
            data-testid="sign-out"
            onClick={session.signOut}
            className="h-8 shrink-0 border border-[var(--color-line)] px-2.5 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]"
          >
            Sign out
          </button>
        </span>
      )}

      <LookSwitch />

      <button
        type="button"
        onClick={() => setProductMode(nextMode)}
        className="h-11 shrink-0 border border-[var(--color-line)] px-2.5 text-sm lg:h-8 font-medium text-[var(--color-ink)] hover:bg-[var(--color-paper-2)]"
        aria-label={
          productMode === "cream" ? "Switch to operator mode" : "Switch to ask mode"
        }
        title={
          productMode === "cream"
            ? "You are in Ask mode. Switch to manage data and access."
            : "You are in Operate mode. Switch to asking questions."
        }
      >
        {productMode === "cream" ? (
          <>
            <span className="lg:hidden">Operate</span>
            <span className="hidden lg:inline">Switch to Operate</span>
          </>
        ) : (
          <>
            <span className="lg:hidden">Ask</span>
            <span className="hidden lg:inline">Switch to Ask</span>
          </>
        )}
      </button>

      {productMode === "graphite" && (
        <select
          aria-label="Role"
          value={role}
          onChange={(e) => setRole(e.target.value as AppRole)}
          className="hidden h-8 border border-[var(--color-line)] bg-transparent px-2 text-sm capitalize lg:inline"
        >
          {ROLES.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
      )}
    </header>
  );
}
