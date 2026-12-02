// Screenshot harness for the report: the real UI on mock data (no daemon, no Gemini).
//   pnpm vite --config vite.shots.config.ts   then   node shots/capture.mjs
import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const mockLive = fileURLToPath(new URL("./shots/mock-live.ts", import.meta.url));

export default defineConfig({
  plugins: [
    react(),
    {
      name: "mock-live",
      enforce: "pre",
      resolveId(source) {
        if (source.endsWith("hooks/use-stc-live")) return mockLive;
      },
    },
  ],
  server: { port: 5199, strictPort: true },
});
