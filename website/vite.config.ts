import { copyFileSync, readFileSync } from "node:fs";
import { previewNotice } from "./scripts/notice";
import { galleryHtml } from "./scripts/gallery";
import { faqInputs, faqPages } from "./scripts/faq";
import { advisers } from "./scripts/lineup";
import { downloadPaths } from "./src/lib/download";
import { defineConfig } from "vite";
import { installersFor } from "./scripts/target";
import { consultation, deployment, footer, head, header, showLegalLinks, structuredData } from "./scripts/site";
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
  return {
    plugins: [faqPages(), { name: "gallery", transformIndexHtml: { order: "pre", handler: (html, { path: file }) => {
      const path = file.replace(/index\.html$/, "");
      const missing = path === "/404.html";
      return showLegalLinks(galleryHtml(html))
        .replace("<!-- head -->", () => missing ? "" : head(html, path) + structuredData(html, path))
        .replace("<!-- header -->", () => header(path))
        .replace("<!-- footer -->", () => footer())
        .replace("<!-- preview-notice -->", previewNotice(deployment?.rehearsal))
        .replace("<!-- screenshot-viewer -->", () => readFileSync("src/screenshot-viewer.html", "utf8"))
        .replace("<!-- enterprise-contact -->", () => consultation("企业版", "咨询企业版"))
        .replace("<!-- lineup -->", () => advisers(deployment?.rehearsal));
    } } }],
    define: {
      __INSTALLERS__: JSON.stringify(installersFor(deployment, process.env)),
    },
    server: {
      proxy: { "/api": `http://127.0.0.1:${workerPort}` },
    },
    build: {
      rollupOptions: { input: ["index.html", "gallery/index.html", "enterprise/index.html", "experts/index.html", "404.html", ...faqInputs] },
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
