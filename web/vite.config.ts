import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: Vite on 5175 proxies the API to `evalbench serve` on 8105. Build: static files served by FastAPI.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { port: 5175, strictPort: true, proxy: { "/api": "http://127.0.0.1:8105" } },
});
