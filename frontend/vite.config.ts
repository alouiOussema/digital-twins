import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development the API runs separately (uvicorn on port 8000):
// requests to /api are forwarded to it.
export default defineConfig({
  plugins: [react()],
  // Plotly (charts + map) is one large file: fine for a local dashboard
  build: { chunkSizeWarningLimit: 6000 },
  server: {
    host: true,
    port: 5173,
    // files edited on Windows reach the Docker container without change events: poll for them
    watch: process.env.VITE_POLL ? { usePolling: true, interval: 300 } : undefined,
    proxy: { "/api": process.env.API_URL ?? "http://localhost:8000" },
  },
});
