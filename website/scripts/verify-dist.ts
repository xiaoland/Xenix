import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { deployment } from "./site";

const { default: parseAPNG } = createRequire(import.meta.url)("apng-js") as typeof import("apng-js");

const html = readFileSync("dist/index.html", "utf8");
const gallery = readFileSync("dist/gallery/index.html", "utf8");
const pages = html + gallery + readFileSync("dist/enterprise/index.html", "utf8") + readFileSync("dist/experts/index.html", "utf8");
const root = "dist/gallery/desktop";
const manifest = JSON.parse(readFileSync(path.join(root, "manifest.json"), "utf8"));
if (process.env.GALLERY_REVISION && manifest.revision !== process.env.GALLERY_REVISION) {
  throw new Error("Gallery and website were built from different commits");
}
for (const item of manifest.files) {
  const url = "/gallery/desktop/" + item.file;
  if (!gallery.includes(url)) throw new Error("Unlisted capture: " + url);
  for (const [file, expected] of [[path.join(root, item.file), item.sha256], [path.join("..", item.input), item.inputSha256]]) {
    if (createHash("sha256").update(readFileSync(file)).digest("hex") !== expected) throw new Error("Changed capture or input: " + file);
  }
}
const assets = [...pages.matchAll(/(?:src|srcset|href)="(\/(?:assets|images|examples|gallery)\/[^"]+)"/g)];
if (!html.includes("Xenix") || !assets.length) throw new Error("Missing homepage content or assets");
for (const [, url] of assets) {
  if (url.startsWith("/gallery/") && !gallery.includes(url)) throw new Error("Site media missing from gallery: " + url);
  const file = path.join("dist", url);
  if (!existsSync(file) || !statSync(file).size) throw new Error(`Missing or empty asset: ${url}`);
}
for (const [, url, content] of gallery.matchAll(/<a\b[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/g)) {
  if (!content.includes("<canvas")) continue;
  const sources = [url, ...Array.from(content.matchAll(/data-motion="([^"]+)"/g), match => match[1])];
  for (const source of sources) {
    const bytes = readFileSync(path.join("dist", source));
    const recording = parseAPNG(Uint8Array.from(bytes).buffer);
    if (recording instanceof Error || recording.frames.length < 2) throw new Error(`Expected an animated recording: ${source}`);
  }
}
const sitemap = readFileSync("dist/sitemap.xml", "utf8");
const addresses = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map(([, address]) => new URL(address));
if (!["/experts/", "/faq/"].every((url) => addresses.some(({ pathname }) => pathname === url))) throw new Error("Incomplete sitemap");
const titles = new Set<string>();
for (const address of addresses) {
  const page = readFileSync("dist" + address.pathname + "index.html", "utf8");
  const title = page.match(/<title>([^<]+)</)?.[1];
  if (!title || titles.has(title)) throw new Error("Missing or repeated title: " + address);
  titles.add(title);
  if (address.pathname.startsWith("/faq/")) {
    // The question or topic must lead the title and the heading alike.
    const heading = page.match(/<h1>([^<]+)<\/h1>/)?.[1].replace(/？$/, "");
    if (!heading || !title.startsWith(heading)) throw new Error("Heading differs from title: " + address);
  }
  if (!/<meta name="description" content="[^"]+"/.test(page)) throw new Error("Missing description: " + address);
  if (!page.includes(`rel="canonical" href="${address}"`)) throw new Error("Wrong canonical address: " + address);
  for (const [, data] of page.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g)) JSON.parse(data);
}
for (const file of readdirSync("dist", { recursive: true, encoding: "utf8" })) {
  if (file.endsWith(".html") && /<!-- (?:head|header|footer|gallery|choices|lineup|enterprise-)/.test(readFileSync(path.join("dist", file), "utf8"))) {
    throw new Error("Unfilled placeholder in " + file);
  }
}
if (!deployment?.rehearsal && readFileSync("dist/experts/index.html", "utf8").includes("waiting")) {
  throw new Error("Placeholder advisers in a public build");
}
const legal = "dist/legal/index.html";
if (process.env.VITE_LEGAL_EDITION) {
  const index = readFileSync(legal, "utf8");
  for (const [, url] of (html + index).matchAll(/href="(\/legal\/(?:[a-z]+\/)?)"/g)) {
    const page = readFileSync("dist" + url + "index.html", "utf8");
    if (!page.includes("<h1>") || page.includes("@@")) throw new Error("Invalid legal document: " + url);
  }
} else if (existsSync(legal)) {
  throw new Error("No terms should be published without an edition");
}
