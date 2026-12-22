import assert from "node:assert/strict";
import { mkdtempSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { getPlatformProxy } from "wrangler";
import worker from "../src/worker/index";
import { migrateLocalD1 } from "./wrangler";

const configPath = "wrangler.worker.toml";
const tempRoot = realpathSync(tmpdir());
const stateDir = mkdtempSync(join(tempRoot, "xenix-website-smoke-"));
const contact = "release-smoke@example.invalid";
const downloadUrl = "https://downloads.example.invalid/Xenix-Setup.exe";
const proxyOptions = {
  configPath,
  envFiles: [],
  persist: { path: join(stateDir, "v3") },
  remoteBindings: false,
};

process.env.WRANGLER_SEND_METRICS = "false";

try {
  migrateLocalD1(configPath, stateDir);
  const first = await getPlatformProxy<{ DB: D1Database }>(proxyOptions);
  try {
    const consumerUrl = "https://downloads.example.invalid/consumer/Xenix-Setup.exe";
    const legacy = { DB: first.env.DB, XENIX_DOWNLOAD_URL: downloadUrl, XENIX_HEADLESS_DOWNLOAD_URL: downloadUrl,
      XENIX_MAC_PREVIEW_URL: downloadUrl, XENIX_MACOS_ARM64_DOWNLOAD_URL: downloadUrl };
    assert.equal((await worker.request("/api/health", {}, legacy)).status, 500);
    assert.deepEqual(await (await worker.request("/api/xenix/editions", {}, legacy)).json(), { editions: [] });
    const misconfigured = {
      ...legacy,
      XENIX_CONSUMER_DOWNLOAD_URL: downloadUrl,
      XENIX_CONSUMER_MAC_PREVIEW_URL: "https://downloads.example.invalid/macos/self-hosted",
      XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL: "https://downloads.example.invalid/macos/self-hosted/arm64/Xenix.dmg",
    };
    assert.deepEqual(await (await worker.request("/api/xenix/editions", {}, misconfigured)).json(), { editions: [] });
    const env = { ...legacy, XENIX_CONSUMER_DOWNLOAD_URL: consumerUrl };
    const health = await worker.request("/api/health", {}, env);
    assert.equal(health.status, 200);
    const availability = await worker.request("/api/xenix/editions", {}, env);
    assert.deepEqual(await availability.json(), { editions: ["consumer"] });
    const base = "https://downloads.example.invalid/macos/consumer";
    const previewEnv = { ...env, XENIX_CONSUMER_MAC_PREVIEW_URL: base + "/" };
    const previews = ["consumer-macos-arm64", "consumer-macos-x86_64"];
    const listed = await worker.request("/api/xenix/editions", {}, previewEnv);
    assert.deepEqual(await listed.json(), { editions: ["consumer", ...previews], previews });
    for (const arch of ["arm64", "x86_64"]) {
      const response = await worker.request("/api/xenix/download", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ contact, edition: "consumer-macos-" + arch }),
      }, previewEnv);
      assert.equal(response.status, 200);
      const result = await response.json() as { downloadUrl: string };
      assert.equal(result.downloadUrl, base + "/" + arch + "/Xenix.dmg");
    }
    for (const url of ["http://example.invalid", "invalid", "https://host.invalid/?q=x"]) {
      const result = await worker.request("/api/xenix/editions", {}, { ...env, XENIX_CONSUMER_MAC_PREVIEW_URL: url });
      assert.deepEqual(await result.json(), { editions: ["consumer"] });
    }
    const macEnv = {
      ...previewEnv,
      XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL: "https://downloads.example.invalid/macos/consumer/arm64/Xenix.dmg",
      XENIX_CONSUMER_MACOS_X86_64_DOWNLOAD_URL: "https://downloads.example.invalid/macos/consumer/x86_64/Xenix.dmg",
    };
    const macEditions = await worker.request("/api/xenix/editions", {}, macEnv);
    assert.deepEqual(await macEditions.json(), { editions: [
      "consumer",
      "consumer-macos-arm64", "consumer-macos-x86_64",
    ] });
    for (const [value, edition, expectedUrl] of [
      [contact.toUpperCase(), undefined, consumerUrl],
      [contact, "consumer", consumerUrl],
      [contact, "consumer-macos-arm64", macEnv.XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL],
      [contact, "consumer-macos-x86_64", macEnv.XENIX_CONSUMER_MACOS_X86_64_DOWNLOAD_URL],
    ]) {
      const response = await worker.request("/api/xenix/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ contact: value, edition }),
      }, macEnv);
      assert.equal(response.status, 200, await response.clone().text());
      const payload = await response.json() as { ok: unknown; downloadUrl: unknown };
      assert.equal(payload.ok, true);
      assert.equal(payload.downloadUrl, expectedUrl);
    }
    for (const edition of ["self-hosted", "headless", "self-hosted-macos-arm64", "self-hosted-macos-x86_64"]) {
      const rejected = await worker.request("/api/xenix/download", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ contact: "blocked@example.invalid", edition }),
      }, macEnv);
      assert.equal(rejected.status, 400);
      assert.equal((await rejected.json() as { code: string }).code, "invalid_edition");
    }
  } finally {
    await first.dispose();
  }

  const reopened = await getPlatformProxy<{ DB: D1Database }>(proxyOptions);
  try {
    const result = await reopened.env.DB.prepare(
      "SELECT contact, contact_type FROM xenix_download_contacts",
    ).all();
    assert.deepEqual(result.results, [{ contact, contact_type: "email" }]);
  } finally {
    await reopened.dispose();
  }
  console.log("Local download smoke passed. The migrated D1 retained one contact after reopening.");
} finally {
  const resolvedStateDir = realpathSync(stateDir);
  assert.equal(dirname(resolvedStateDir), tempRoot);
  rmSync(resolvedStateDir, { recursive: true, force: true });
}
