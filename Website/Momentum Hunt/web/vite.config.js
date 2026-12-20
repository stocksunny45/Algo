import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", assetsInlineLimit: 0 },
  // local testing: index values come from the live server
  preview: { proxy: { "/market": { target: "http://191.215.51.70", changeOrigin: true }, "/api": { target: "http://191.215.51.70", changeOrigin: true } } },
  server: { proxy: { "/market": { target: "http://191.215.51.70", changeOrigin: true }, "/api": { target: "http://191.215.51.70", changeOrigin: true } } },
});
