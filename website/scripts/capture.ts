import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { platform } from "node:os";
import { chromium } from "playwright-core";
import { preview } from "vite";

const executablePath = process.env.CHROME_PATH;
const browser = await chromium.launch(executablePath ? { executablePath } : { channel: "chrome" });
const output = "ui-captures";
mkdirSync(output, { recursive: true });
const revision = execFileSync("git", ["rev-parse", "HEAD"], { encoding: "utf8" }).trim();
const captures = [];
const site = await preview({ preview: { host: "127.0.0.1", port: 0 } });
try {
  for (const viewport of [{ width: 1440, height: 960 }, { width: 390, height: 844 }]) {
    const page = await browser.newPage({ viewport, reducedMotion: "reduce" });
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    let homeMedia: { poster: string; target: string }[] = [];
    for (const [name, path] of [["home", "/"], ["gallery", "/gallery/"]]) {
      if (path === "/") await page.goto(site.resolvedUrls!.local[0]);
      else {
        await page.locator('main a[href="/gallery/"]').click();
        await page.waitForURL("**/gallery/");
      }
      const media = await page.evaluate(async () => {
        await document.fonts.ready;
        const images = Array.from(document.images).filter(image => image.hasAttribute("src"));
        await Promise.all(images.map(image => { image.loading = "eager"; return image.decode(); }));
        return Array.from(document.querySelectorAll<HTMLAnchorElement>(".shot"), link => {
          const source = link.querySelector("source");
          const target = source && matchMedia(source.media).matches ? source.dataset.motion! : link.href;
          return {
            poster: new URL(link.querySelector("img")!.currentSrc).pathname,
            target: new URL(target, location.href).pathname,
          };
        });
      });
      assert(media.length > 0, "Expected screenshots");
      if (path === "/") homeMedia = media;
      else for (const item of homeMedia) {
        assert(media.some(entry => entry.poster === item.poster && entry.target === item.target),
          "Homepage media missing from gallery: " + item.poster);
      }
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Horizontal overflow");
      const file = name + "-" + viewport.width + ".png";
      await page.screenshot({ path: output + "/" + file, fullPage: true, animations: "disabled" });
      captures.push({ file, path, viewport, media });
      if (path === "/") {
        for (const section of await page.locator("main section:has(.subjects:visible)").all()) {
          const seen = new Set<string>();
          for (const button of await section.locator(".subjects").getByRole("button").all()) {
            await button.click();
            const view = await section.locator(".shot:visible img").evaluate(async image => {
              const active = image as HTMLImageElement;
              await active.decode();
              return active.currentSrc;
            });
            assert(!seen.has(view), "Choosing a different example did not change the visible media");
            seen.add(view);
          }
        }
      }
    }
    for (const kind of ["still", "motion"]) {
      await page.locator(`[data-filter="${kind}"]`).click();
      const visible = page.locator("[data-kind]:visible");
      assert((await visible.count()) > 0);
      assert(await visible.evaluateAll((items, value) => items.every(item => item.dataset.kind === value), kind));
      await visible.first().getByRole("link").click();
      const dialog = page.getByRole("dialog");
      if (kind === "motion") {
        const playback = dialog.locator(".playback");
        await playback.click();
        await dialog.locator("canvas").waitFor({ state: "visible", timeout: 8000 });
        const first = await dialog.locator("canvas").evaluate(node => (node as HTMLCanvasElement).toDataURL());
        await page.waitForFunction(previous => {
          const frame = document.querySelector<HTMLCanvasElement>("dialog canvas")!;
          return frame.toDataURL() !== previous;
        }, first, { polling: 200, timeout: 8000 });
        await playback.click();
      } else {
        await dialog.locator("img:visible").evaluate(image => (image as HTMLImageElement).decode());
      }
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "hidden" });
    }
    await page.goto(site.resolvedUrls!.local[0]);
    await page.locator('#download a[href="/enterprise/"]').click();
    await page.waitForURL("**/enterprise/");
    await page.locator("main img").evaluateAll(images =>
      Promise.all(images.map(image => (image as HTMLImageElement).decode())));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Enterprise page overflow");
    const file = "enterprise-" + viewport.width + ".png";
    await page.screenshot({ path: output + "/" + file, fullPage: true });
    captures.push({ file, path: "/enterprise/", viewport, media: [] });
    const response = await page.goto(new URL("/experts/", site.resolvedUrls!.local[0]).href);
    assert(response?.ok(), "Experts page did not load");
    await page.getByRole("heading", { level: 1 }).first().waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Experts page overflow");
    const experts = "experts-" + viewport.width + ".png";
    await page.screenshot({ path: output + "/" + experts, fullPage: true });
    captures.push({ file: experts, path: "/experts/", viewport, media: [] });
    if (existsSync("dist/legal/index.html")) {
      await page.goto(new URL("/legal/", site.resolvedUrls!.local[0]).href);
      const links = await page.locator(".directory a").evaluateAll(nodes => nodes.map(node => node.getAttribute("href")!));
      for (const path of links) {
        await page.goto(new URL(path, site.resolvedUrls!.local[0]).href);
        await page.getByRole("heading", { level: 1 }).waitFor();
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Overflow at " + path);
        const file = "legal-" + path.split("/")[2] + "-" + viewport.width + ".png";
        await page.screenshot({ path: output + "/" + file, fullPage: true });
        captures.push({ file, path, viewport, media: [] });
      }
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
  writeFileSync(output + "/manifest.json", JSON.stringify({
    revision, platform: platform(), browser: browser.version(), captures,
  }, null, 2));
} finally {
  await browser.close();
  site.httpServer.close();
}
