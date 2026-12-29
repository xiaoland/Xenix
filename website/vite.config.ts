import { configuredDownload, editions, downloadPaths } from "./src/lib/download";
import { defineConfig } from "vite";
import { DEFAULT_WORKER_PORT, loadLocalDevVars, optionalEnv } from "./scripts/env";

export default defineConfig(({ command }) => {
  if (command === "serve") {
    loadLocalDevVars(process.cwd(), ["WORKER_PORT", ...Object.keys(downloadPaths)]);
  }
  const workerPort = optionalEnv("WORKER_PORT") ?? DEFAULT_WORKER_PORT;

  // Send only validated public installer URLs to the browser.
  const installers = Object.fromEntries(editions.flatMap((edition) => {
    const target = configuredDownload(process.env, edition);
    return target ? [[edition, target]] : [];
  }));
  return {
    define: { __INSTALLERS__: JSON.stringify(installers) },
    server: {
      proxy: { "/api": `http://127.0.0.1:${workerPort}` },
    },
    build: {
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
