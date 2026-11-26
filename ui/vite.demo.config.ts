import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Standalone build of the face preview (no daemon needed), for hosting as a single page.
// Everything (JS, CSS, fonts) is inlined by scripts/build-face-demo.py afterwards.
export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  base: "./",
  build: {
    outDir: "dist-demo",
    emptyOutDir: true,
    assetsInlineLimit: 1_000_000, // fonts become data: URIs
    cssCodeSplit: false,
    rollupOptions: {
      input: fileURLToPath(new URL("./demo.html", import.meta.url)),
      output: { inlineDynamicImports: true },
    },
  },
});
