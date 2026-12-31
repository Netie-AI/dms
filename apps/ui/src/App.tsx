import type { ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AppShell } from "@/components/AppShell";
import { SignInGate, useSession } from "@/components/SignInGate";
import { AppProvider } from "@/context/AppContext";
import { useFeatures } from "@/lib/features";
import { AdminPage } from "@/pages/AdminPage";
import { AmendPage } from "@/pages/AmendPage";
import { AuditPage } from "@/pages/AuditPage";
import { BusinessPage } from "@/pages/BusinessPage";
import { ChatPage } from "@/pages/ChatPage";
import { ContextPage } from "@/pages/ContextPage";
import { InsightsPage } from "@/pages/InsightsPage";
import { LibraryPage } from "@/pages/LibraryPage";
import { OntologyPage } from "@/pages/OntologyPage";
import { RulesPage } from "@/pages/RulesPage";
import { RunsPage } from "@/pages/RunsPage";
import { SpacesPage } from "@/pages/SpacesPage";
import { StudioPage } from "@/pages/StudioPage";
import { TrustPage } from "@/pages/TrustPage";

function FeatureRoute({ feature, children }: { feature: string; children: ReactNode }) {
  const features = useFeatures();
  if (features === null) return null;
  if (features[feature] !== true) return <Navigate to="/" replace />;
  return children;
}

/** The admin page lists the whole company, and the server closes it to signed-in people. */
function AdminRoute() {
  return useSession() ? <Navigate to="/" replace /> : <AdminPage />;
}

let opened = false;
/** The app opens on the business page when it is on. Chat keeps "/" after that. */
function Home() {
  const features = useFeatures();
  const { key, state } = useLocation();
  const first = !opened && key === "default" && !state;
  if (first && features === null) return null;
  opened = true;
  if (first && features?.business_view) return <Navigate to="/business" replace />;
  return <ChatPage />;
}

export default function App() {
  return (
    // STUDIO-SIGNIN-01: with sign-in on, nothing below loads until a person signs in.
    <SignInGate>
      <AppProvider>
        <BrowserRouter>
          <Routes>
            <Route element={<AppShell />}>
              <Route index element={<Home />} />
              <Route
                path="business"
                element={
                  <FeatureRoute feature="business_view">
                    <BusinessPage />
                  </FeatureRoute>
                }
              />
              <Route
                path="context"
                element={
                  <FeatureRoute feature="context_lens">
                    <ContextPage />
                  </FeatureRoute>
                }
              />
              <Route path="spaces" element={<SpacesPage />} />
              <Route path="library" element={<LibraryPage />} />
              <Route path="studio" element={<StudioPage />} />
              <Route path="ontology" element={<OntologyPage />} />
              <Route path="amend" element={<AmendPage />} />
              <Route path="audit" element={<AuditPage />} />
              <Route path="trust" element={<TrustPage />} />
              <Route path="runs" element={<RunsPage />} />
              <Route path="admin" element={<AdminRoute />} />
              <Route
                path="rules"
                element={
                  <FeatureRoute feature="company_rules">
                    <RulesPage />
                  </FeatureRoute>
                }
              />
              <Route
                path="insights"
                element={
                  <FeatureRoute feature="insight_proof">
                    <InsightsPage />
                  </FeatureRoute>
                }
              />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
        </BrowserRouter>
      </AppProvider>
    </SignInGate>
  );
}
