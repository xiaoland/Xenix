import { copyFileSync, readFileSync } from "node:fs";
import { previewNotice } from "./scripts/notice";
import { galleryHtml } from "./scripts/gallery";
import { downloadPaths } from "./src/lib/download";
import { defineConfig } from "vite";
import { installersFor, readTarget } from "./scripts/target";
import { DEFAULT_WORKER_PORT, loadLocalDevVars, optionalEnv } from "./scripts/env";

export default defineConfig(({ command }) => {
  // Keep stable public URLs for the Vite pages and the separately rendered legal pages.
  const logos = new URL("../src/xenix/resources/logo/", import.meta.url);
  for (const [source, output] of [
    ["on-light.svg", "app-icon.svg"],
    ["small/on-light.svg", "app-icon-small.svg"],
    ["small/on-dark.svg", "app-icon-small-on-dark.svg"],
  ]) {
    copyFileSync(new URL(source, logos), "public/images/xenix/" + output);
  }
  if (command === "serve") {
    loadLocalDevVars(process.cwd(), ["WORKER_PORT", ...Object.keys(downloadPaths)]);
  }
  const workerPort = optionalEnv("WORKER_PORT") ?? DEFAULT_WORKER_PORT;

  const name = optionalEnv("XENIX_TARGET");
  const deployment = name ? readTarget(name) : undefined;
  return {
    plugins: [{ name: "gallery", transformIndexHtml: { order: "pre", handler: (html) => {
      const email = process.env.LEGAL_CONTACT;
      const contact = email && /^[\w.+-]+@[\w.-]+$/.test(email)
        ? '<a class="primary" href="mailto:' + email + '?subject=择析企业版咨询">咨询企业版</a><small>' + email + '</small>'
        : "";
      return galleryHtml(html)
        .replace("<!-- preview-notice -->", previewNotice(deployment?.rehearsal))
        .replace("<!-- screenshot-viewer -->", () => readFileSync("src/screenshot-viewer.html", "utf8"))
        .replace("<!-- enterprise-contact -->", contact);
    } } }],
    define: {
      __INSTALLERS__: JSON.stringify(installersFor(deployment, process.env)),
    },
    server: {
      proxy: { "/api": `http://127.0.0.1:${workerPort}` },
    },
    build: {
      rollupOptions: { input: ["index.html", "gallery/index.html", "enterprise/index.html"] },
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
