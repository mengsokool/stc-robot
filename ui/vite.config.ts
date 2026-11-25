import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In dev, the daemon runs on :8000 and Vite proxies its endpoints.
const daemon = "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  server: {
    proxy: {
      "/api": daemon,
      "/media": daemon,
      "/ws": { target: daemon, ws: true },
    },
  },
});
