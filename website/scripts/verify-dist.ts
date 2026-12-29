import { existsSync, readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const { default: parseAPNG } = createRequire(import.meta.url)("apng-js") as typeof import("apng-js");

const html = readFileSync("dist/index.html", "utf8");
const assets = [...html.matchAll(/(?:src|srcset|href)="(\/(?:assets|images|examples)\/[^"]+)"/g)];
if (!html.includes("Xenix") || !assets.length) throw new Error("Missing homepage content or assets");
for (const [, url] of assets) {
  const file = path.join("dist", url);
  if (!existsSync(file) || !statSync(file).size) throw new Error(`Missing or empty asset: ${url}`);
}
for (const [, url, content] of html.matchAll(/<a\b[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/g)) {
  if (!content.includes("<canvas")) continue;
  const sources = [url, ...Array.from(content.matchAll(/data-motion="([^"]+)"/g), match => match[1])];
  for (const source of sources) {
    const bytes = readFileSync(path.join("dist", source));
    const recording = parseAPNG(Uint8Array.from(bytes).buffer);
    if (recording instanceof Error || recording.frames.length < 2) throw new Error(`Expected an animated recording: ${source}`);
  }
}
const legal = "dist/legal/index.html";
if (process.env.VITE_LEGAL_EDITION) {
  const page = readFileSync(legal, "utf8");
  for (const [, id] of html.matchAll(/href="\/legal\/#([a-z]+)"/g)) {
    if (!page.includes(`id="${id}"`)) throw new Error(`Missing legal target: ${id}`);
  }
} else if (existsSync(legal)) {
  throw new Error("No terms should be published without an edition");
}
