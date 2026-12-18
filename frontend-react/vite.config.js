import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development, Vite serves the app on :5173 and forwards API calls to the
// FastAPI backend on :8000, so the browser sees one origin and cookies work.
// In normal use, run `npm run build` and the backend serves the built app
// itself on :8000 (see README: "Use it from your phone").
const backend = { target: "http://127.0.0.1:8000", changeOrigin: false, secure: false };
const apiPaths = [
  "/api", "/auth", "/users", "/chat", "/jobs", "/pair", "/sessions", "/models",
  "/projects", "/history", "/artifacts", "/download", "/sentry", "/system",
];

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    proxy: Object.fromEntries(apiPaths.map((path) => [path, backend])),
  },
});
