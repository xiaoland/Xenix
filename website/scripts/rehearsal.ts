import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { requireEnv } from "./env";
import { runWrangler } from "./wrangler";

type Target = {
  rehearsal: boolean;
  website: { host: string; worker: string };
  previewDownloads: { bucket: string; region: string; prefix: string; files: Record<string, string> };
  pricesFen: number[];
};
const name = requireEnv("XENIX_TARGET");
if (!/^[a-z][a-z0-9-]*$/.test(name)) throw new Error("Invalid target name");
const target: Target = JSON.parse(readFileSync(`../infra/consumer/targets/${name}.json`, "utf8"));
if (!target.rehearsal) throw new Error("Expected a rehearsal target");
const { website, previewDownloads: downloads } = target;
const config = ".wrangler/site.json";
const origin = `https://${website.host}`;

async function build() {
  const root = `https://${downloads.bucket}.oss-${downloads.region}.aliyuncs.com/published/${downloads.prefix}`;
  const links: Record<string, string> = {};
  for (const [platform, file] of Object.entries(downloads.files)) {
    const url = `${root}/${file}`;
    const response = await fetch(url, { method: "HEAD", signal: AbortSignal.timeout(25000) });
    if (response.status === 404) {
      console.warn(`Skipping unpublished installer for ${platform}`);
      continue;
    }
    if (!response.ok || !Number(response.headers.get("content-length"))) {
      throw new Error(`Missing ${platform} installer at ${url} (HTTP ${response.status})`);
    }
    links[platform] = url;
  }
  if (!Object.keys(links).length) throw new Error("No rehearsal installers available");
  execFileSync("pnpm", ["run", "build"], {
    stdio: "inherit",
    env: { ...process.env, VITE_PREVIEW_DOWNLOADS: JSON.stringify(links), VITE_LEGAL_EDITION: "draft",
      LEGAL_PRICES_FEN: JSON.stringify(target.pricesFen) },
  });
  execFileSync("pnpm", ["run", "verify:dist"], { stdio: "inherit", env: { ...process.env, VITE_LEGAL_EDITION: "draft" } });
  writeFileSync("dist/_headers", "/*\n  X-Robots-Tag: noindex, nofollow\n  Referrer-Policy: no-referrer\n");
  writeFileSync("dist/robots.txt", "User-agent: *\nDisallow: /\n");
  mkdirSync(".wrangler", { recursive: true });
  writeFileSync(config, JSON.stringify({
    name: website.worker, compatibility_date: "2026-03-01", workers_dev: false, preview_urls: false,
    routes: [{ pattern: website.host, custom_domain: true }],
    assets: { directory: "../dist" },
  }));
  runWrangler(["deploy", "--dry-run", "--config", config]);
}

async function verify() {
  for (let attempt = 0; attempt < 15; attempt++) {
    try {
      for (const path of ["/", "/legal/"]) {
        const response = await fetch(origin + path, { signal: AbortSignal.timeout(10000) });
        if (!response.ok || !response.headers.get("x-robots-tag")?.includes("noindex") ||
            await response.text() !== readFileSync(`dist${path}index.html`, "utf8")) {
          throw new Error(`Unexpected response from ${origin}${path}`);
        }
      }
      console.log(`Checked ${origin}/ and ${origin}/legal/`);
      return;
    } catch (error) {
      if (attempt === 14) throw error;
      await delay(8000);
    }
  }
}

switch (process.argv[2]) {
  case "build": await build(); break;
  case "deploy":
    runWrangler(["deploy", "--config", config]);
    await verify();
    break;
  default: throw new Error("Expected build or deploy");
}
