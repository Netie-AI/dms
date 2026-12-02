import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useSession } from "@/components/SignInGate";
import { useApp, useNavCollapsed } from "@/context/AppContext";
import { downloadDocx, downloadPptx } from "@/lib/officeExport";
import { ceoSafeHref, type ProductMode } from "@/lib/productMode";
import { phoneNavTarget, useFocusHandoff } from "@/lib/useFocusHandoff";
import {
  CreateLaunchSheet,
  focusComposer,
  type CreateKind,
} from "@/components/studio/CreateLaunchSheet";
import type { AppRole } from "@/lib/types";

const ROLES: AppRole[] = ["viewer", "steward", "admin"];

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
    latestAnswer,
  } = useApp();
  const session = useSession();
  const navCollapsed = useNavCollapsed();
  // The sidebar toggle is display:none below lg; a focused one goes to the phone's More button.
  const toggle = useRef<HTMLButtonElement | null>(null);
  useFocusHandoff((lost) => (lost === toggle.current ? phoneNavTarget(null) : null));
  const navigate = useNavigate();
  const [newOpen, setNewOpen] = useState(false);
  const [createKind, setCreateKind] = useState<CreateKind | null>(null);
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
    <>
    <header
      // An open drawer or Sources sheet is modal: the top bar behind it takes no focus or taps.
      inert={inert}
      className="relative z-40 flex h-12 max-lg:short:h-[45px] min-w-0 shrink-0 items-center gap-2 overflow-visible border-b border-[var(--color-line)] bg-[var(--color-panel)]/90 px-2 backdrop-blur-sm lg:gap-3 lg:px-3">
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
        value={activeSpaceId ?? ""}
        onChange={(e) =>
          setActiveSpaceId(e.target.value === "" ? null : e.target.value)
        }
        className="h-11 min-w-[8rem] flex-1 lg:h-8 border border-[var(--color-line)] bg-transparent px-2 text-sm lg:max-w-[12rem] lg:flex-none"
      >
        <option value="">Company (default ACL)</option>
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
          className="h-11 shrink-0 border border-[var(--color-accent)] bg-[var(--color-accent)] px-3 lg:h-8 text-sm font-medium text-[var(--color-on-accent)]"
          aria-expanded={newOpen}
          aria-haspopup="menu"
        >
          <span className="lg:hidden">New</span>
          <span className="hidden lg:inline">+ New</span>
        </button>
        {newOpen && (
          <div
            role="menu"
            aria-label="New"
            data-testid="topbar-new-menu"
            className="absolute top-full z-50 mt-1 min-w-[11rem] border border-[var(--color-line)] bg-[var(--color-panel)] py-1 shadow-sm max-lg:right-0 max-lg:left-auto lg:left-0"
          >
            <button
              type="button"
              role="menuitem"
              className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)] max-lg:min-h-11"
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
                role="menuitem"
                className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)] max-lg:min-h-11"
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
              role="menuitem"
              className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)] max-lg:min-h-11"
              onClick={() => {
                setNewOpen(false);
                navigate("/spaces");
              }}
            >
              New Space
            </button>
            <button
              type="button"
              role="menuitem"
              className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)]"
              onClick={() => {
                setNewOpen(false);
                setCreateKind("app");
              }}
            >
              Create app
            </button>
            <button
              type="button"
              role="menuitem"
              className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)]"
              onClick={() => {
                setNewOpen(false);
                setCreateKind("doc");
              }}
            >
              Create doc
            </button>
            <button
              type="button"
              role="menuitem"
              className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)]"
              onClick={() => {
                setNewOpen(false);
                setCreateKind("slides");
              }}
            >
              Create slides
            </button>
            {connectItem && (
              <button
                type="button"
                role="menuitem"
                className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)]"
                onClick={() => {
                  setNewOpen(false);
                  navigate(connectItem.to);
                }}
              >
                {connectItem.label}
              </button>
            )}
            <button
              type="button"
              role="menuitem"
              className="block w-full px-3 py-1.5 text-left text-sm hover:bg-[var(--color-paper-2)]"
              onClick={() => {
                setNewOpen(false);
                navigate("/admin");
              }}
            >
              Settings
            </button>
          </div>
        )}
      </div>

      <Link
        to="/spaces"
        className="hidden h-8 shrink-0 items-center border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-2.5 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] lg:flex"
        title="Manage Spaces -- scope, sources, members"
        aria-label="Manage Spaces"
      >
        <span className="lg:hidden">Spaces</span>
        <span className="hidden lg:inline">Manage</span>
      </Link>

      <Link
        to="/library"
        className="hidden h-8 shrink-0 items-center gap-1.5 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-2.5 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] lg:flex"
        title="Data Map — warehouse & bronze browser"
        aria-label="Open Database Library"
      >
        <span className="font-mono text-[11px] leading-none" aria-hidden>
          DB
        </span>
        <span className="hidden sm:inline">Library</span>
      </Link>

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
        {apiOnline === true ? "API · ok" : apiOnline === false ? "API · offline" : "API · …"}
      </span>

      <span className="hidden text-[10px] uppercase tracking-[0.12em] text-[var(--color-ink-muted)] lg:inline">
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
            className="h-8 shrink-0 border border-[var(--color-line)] px-2.5 text-xs text-[var(--color-ink)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]"
          >
            Sign out
          </button>
        </span>
      )}

      <button
        type="button"
        onClick={() => setProductMode(nextMode)}
        className="h-11 shrink-0 border border-[var(--color-accent)] px-2.5 text-xs lg:h-8 font-medium text-[var(--color-accent)] hover:bg-[var(--color-accent-soft)]"
        aria-label={
          productMode === "cream" ? "Switch to operator mode" : "Switch to ask mode"
        }
        title={
          productMode === "cream"
            ? "Ask mode (Claude-white). Switch to operator chrome."
            : "Operator mode. Switch to ask / Claude-white."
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
    {createKind && (
      <CreateLaunchSheet
        kind={createKind}
        hasAnswer={!!latestAnswer}
        onClose={() => setCreateKind(null)}
        onAsk={() => {
          setCreateKind(null);
          navigate("/");
          focusComposer();
        }}
        onSave={
          !latestAnswer
            ? undefined
            : createKind === "doc"
              ? () => downloadDocx(latestAnswer)
              : createKind === "slides"
                ? () => downloadPptx(latestAnswer)
                : undefined
        }
      />
    )}
    </>
  );
}
