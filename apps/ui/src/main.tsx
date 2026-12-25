import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./index.css";
import "./lib/tapPad";
import { installApiBaseFetch } from "./lib/publicEnv";
import { installSessionFetch } from "./lib/session";

// Public prefix from window.__ENV, then Vite. Unset stays same-origin /api.
installApiBaseFetch();
// STUDIO-SIGNIN-01: every same-origin /api call carries the signed-in person's session.
installSessionFetch();

// Production only: in dev a cached shell fights Vite's module reloads.
if (import.meta.env.PROD && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((err) => {
      console.warn("DMS offline shell unavailable:", err);
    });
  });
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
