/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Développement : `npm run dev` sert l'interface sur http://localhost:5173/rag/ et relaie les
// appels vers l'API (RAG_API, http://localhost:8000 par défaut ; ou l'API du PC fixe par
// Tailscale). Même origine pour le navigateur : le cookie de session fonctionne comme en prod.
const api = process.env.RAG_API ?? "http://localhost:8000";
const proxied = ["/auth", "/ask", "/conversations", "/documents", "/collections", "/admin", "/health", "/voice"];

export default defineConfig({
  base: "/rag/", // servie par FastAPI sous /rag/ (api/app/main.py)
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(proxied.map((path) => [path, { target: api, changeOrigin: true }])),
  },
  test: { environment: "node" },
});
