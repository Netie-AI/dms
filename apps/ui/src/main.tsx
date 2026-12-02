import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./index.css";
import "./lib/tapPad";
import { installSessionFetch } from "./lib/session";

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
