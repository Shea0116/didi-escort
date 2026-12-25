import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

const pages: Record<string, string> = {
  "/pad": "/index.html",
  "/console": "/console.html",
  "/family": "/family.html",
};

function mpaRoutes(): Plugin {
  function rewrite(req: { url?: string | undefined }, _res: unknown, next: () => void) {
    const url = new URL(req.url ?? "/", "http://localhost");
    const page = pages[url.pathname.replace(/\/$/, "")];
    if (page) req.url = page + url.search;
    next();
  }

  return {
    name: "escort-routes",
    configureServer(server) { server.middlewares.use(rewrite); },
    configurePreviewServer(server) { server.middlewares.use(rewrite); },
  };
}

export default defineConfig({
  appType: "mpa",
  plugins: [mpaRoutes(), react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  build: {
    rollupOptions: {
      input: {
        patient: resolve(__dirname, "index.html"),
        staff: resolve(__dirname, "console.html"),
        family: resolve(__dirname, "family.html"),
      },
    },
  },
});
