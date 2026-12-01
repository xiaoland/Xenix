import { defineConfig } from "vite";
import { DEFAULT_WORKER_PORT, loadLocalDevVars, optionalEnv } from "./scripts/env";

export default defineConfig(({ command }) => {
  if (command === "serve") {
    loadLocalDevVars(process.cwd(), ["WORKER_PORT"]);
  }
  const workerPort = optionalEnv("WORKER_PORT") ?? DEFAULT_WORKER_PORT;

  return {
    server: {
      proxy: { "/api": `http://127.0.0.1:${workerPort}` },
    },
    build: {
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
