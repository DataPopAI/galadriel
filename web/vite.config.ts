import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The gateway serves the built app (web/dist) behind the owner login; in development, /api and /ws are
// proxied to a local gateway on :8000.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", sourcemap: false, target: "es2022" },
  server: {
    proxy: { "/api": "http://127.0.0.1:8000", "/ws": { target: "ws://127.0.0.1:8000", ws: true } },
  },
});
