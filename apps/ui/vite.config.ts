import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const root = path.dirname(fileURLToPath(import.meta.url));

/** Inter is OFL-1.1: its licence ships beside the font files in assets/. */
function interLicence(): Plugin {
  return {
    name: "dms-inter-licence",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "assets/Inter-OFL.txt",
        source: readFileSync(path.join(root, "node_modules/@fontsource-variable/inter/LICENSE"), "utf8"),
      });
    },
  };
}

export default defineConfig({
  // Swap: the banner reads the same DMS_RUNTIME_SELFCHECK name as the API
  // setting. DMS_API_BASE is the public API prefix (default /api). Each
  // prefix is the full name, so other DMS_* values stay out of the bundle.
  // Unset is off for the banner, and /api for the base.
  // DMS_CREW_URL is the public address of Netie Crew for "Make it a job" (crew issue #13).
  // Swap: a site without Crew leaves it unset and the button is not drawn.
  envPrefix: ["VITE_", "DMS_RUNTIME_SELFCHECK", "DMS_API_BASE", "DMS_CREW_URL"],
  plugins: [react(), tailwindcss(), interLicence()],
  resolve: {
    alias: {
      "@": path.join(root, "src"),
    },
  },
  server: {
    port: Number(process.env.VITE_UI_PORT ?? 3000),
    proxy: {
      "/api": {
        // Override when running a second stack beside a live one on :8090.
        target: process.env.VITE_API_TARGET ?? "http://127.0.0.1:8090",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, ""),
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
  },
});
