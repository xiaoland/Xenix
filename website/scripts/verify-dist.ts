import { existsSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

const html = readFileSync("dist/index.html", "utf8");
const assets = [...html.matchAll(/(?:src|href)="(\/(?:assets|images)\/[^"]+)"/g)];
if (!html.includes("Xenix") || !assets.length) throw new Error("Missing homepage content or assets");
for (const [, url] of assets) {
  const file = path.join("dist", url);
  if (!existsSync(file) || !statSync(file).size) throw new Error(`Missing or empty asset: ${url}`);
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
