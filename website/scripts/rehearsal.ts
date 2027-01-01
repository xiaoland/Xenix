import { execFileSync } from "node:child_process";
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { requireEnv } from "./env";
import { readTarget } from "./target";
import { runWrangler } from "./wrangler";

const target = readTarget(requireEnv("XENIX_TARGET"));
if (!target.rehearsal) throw new Error("Expected a rehearsal target");
const { website } = target;
const config = ".wrangler/site.json";
const origin = `https://${website.host}`;

async function build() {
  const env = { ...process.env, VITE_LEGAL_EDITION: "draft" };
  for (const step of ["build", "verify:dist"]) execFileSync("pnpm", ["run", step], { stdio: "inherit", env });
  writeFileSync("dist/_headers", "/*\n  X-Robots-Tag: noindex, nofollow\n  Referrer-Policy: no-referrer\n");
  writeFileSync("dist/robots.txt", "User-agent: *\nDisallow: /\n");
  mkdirSync(".wrangler", { recursive: true });
  writeFileSync(config, JSON.stringify({
    name: website.worker, compatibility_date: "2026-03-01", workers_dev: false, preview_urls: false,
    routes: [{ pattern: website.host, custom_domain: true }],
    assets: { directory: "../dist", not_found_handling: "404-page" },
  }));
  runWrangler(["deploy", "--dry-run", "--config", config]);
}

async function verify() {
  for (let attempt = 0; attempt < 15; attempt++) {
    try {
      const policies = readdirSync("dist/legal", { withFileTypes: true }).filter(f => f.isDirectory());
      for (const path of ["/", "/gallery/", "/enterprise/", "/experts/", "/legal/", ...policies.map(f => "/legal/" + f.name + "/")]) {
        const response = await fetch(origin + path, { signal: AbortSignal.timeout(10000) });
        if (!response.ok || !response.headers.get("x-robots-tag")?.includes("noindex") ||
            await response.text() !== readFileSync(`dist${path}index.html`, "utf8")) {
          throw new Error(`Unexpected response from ${origin}${path}`);
        }
      }
      console.log(`Checked ${origin}/, /gallery/, /enterprise/, /experts/ and /legal/`);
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
