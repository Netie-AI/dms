import { Outlet, useLocation } from "react-router-dom";
import { ActivityToast } from "@/components/ActivityToast";
import { ReportProblem } from "@/components/FeedbackLoop";
import { ApiOfflineBanner } from "@/components/ApiOfflineBanner";
import { DemoFallbackBanner } from "@/components/DemoFallbackBanner";
import { LeftNav } from "@/components/LeftNav";
import { SourcePanel } from "@/components/SourcePanel";
import { TabBar } from "@/components/TabBar";
import { TopBar } from "@/components/TopBar";
import { useApp, useNavCollapsed, useSourcePanelOpen } from "@/context/AppContext";
import { useIsLg } from "@/lib/viewport";

function SpaceDeepLinkNotice() {
  const { spaceLinkNotice } = useApp();
  if (!spaceLinkNotice) return null;
  return (
    <div
      role="status"
      className="shrink-0 border-b border-[var(--color-line)] bg-[var(--color-paper-2)] px-4 py-2 text-center text-xs text-[var(--color-ink)]"
    >
      {spaceLinkNotice}
    </div>
  );
}

export function AppShell() {
  const { pathname } = useLocation();
  const onChat = pathname === "/";
  const navCollapsed = useNavCollapsed();
  const isLg = useIsLg();
  const sourcePanelOpen = useSourcePanelOpen();
  // Below lg the drawer and the Sources sheet are modal overlays.
  const overlay = !isLg && (!navCollapsed || (onChat && sourcePanelOpen));

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-x-hidden">
      <TopBar inert={overlay} />
      <SpaceDeepLinkNotice />
      <DemoFallbackBanner />
      <ApiOfflineBanner />
      <div className="flex min-h-0 min-w-0 flex-1">
        <div
          data-testid="left-nav-slot"
          className="max-lg:w-0 max-lg:min-w-0 max-lg:shrink-0 max-lg:overflow-visible lg:contents"
        >
          <LeftNav />
        </div>
        <main inert={overlay} className="min-w-0 flex-1 overflow-hidden">
          <Outlet />
        </main>
        {onChat ? (
          <div
            data-testid="source-panel-slot"
            className="max-lg:w-0 max-lg:min-w-0 max-lg:shrink-0 max-lg:overflow-visible lg:contents"
          >
            <SourcePanel />
          </div>
        ) : null}
      </div>
      <TabBar inert={overlay} />
      <ActivityToast />
      <ReportProblem />
    </div>
  );
}
