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
    proxy: { "/api": process.env.API_URL ?? "http://localhost:8000" },
  },
});
