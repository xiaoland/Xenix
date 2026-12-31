import { previewNotice } from "./scripts/notice";
import { galleryHtml } from "./scripts/gallery";
import { downloadPaths } from "./src/lib/download";
import { defineConfig } from "vite";
import { installersFor, readTarget } from "./scripts/target";
import { DEFAULT_WORKER_PORT, loadLocalDevVars, optionalEnv } from "./scripts/env";

export default defineConfig(({ command }) => {
  if (command === "serve") {
    loadLocalDevVars(process.cwd(), ["WORKER_PORT", ...Object.keys(downloadPaths)]);
  }
  const workerPort = optionalEnv("WORKER_PORT") ?? DEFAULT_WORKER_PORT;

  const name = optionalEnv("XENIX_TARGET");
  const deployment = name ? readTarget(name) : undefined;
  return {
    plugins: [{ name: "gallery", transformIndexHtml: { order: "pre", handler: (html) => {
      const email = process.env.LEGAL_CONTACT;
      const contact = email && /^[\w.+-]+@[\w.-]+$/.test(email) ? "mailto:" + email + "?subject=择析企业版咨询" : "";
      return galleryHtml(html)
        .replace("<!-- preview-notice -->", previewNotice(deployment?.rehearsal))
        .replace(/<a [^>]*data-enterprise>.*?<\/a>/, tag => contact ? tag.replace("/legal/#support", contact) : "");
    } } }],
    define: {
      __INSTALLERS__: JSON.stringify(installersFor(deployment, process.env)),
      __CLOUD_CLIENT__: deployment?.rehearsal || process.env.VITE_CONSUMER_LIVE === "true",
    },
    server: {
      proxy: { "/api": `http://127.0.0.1:${workerPort}` },
    },
    build: {
      rollupOptions: { input: ["index.html", "gallery/index.html"] },
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
