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
    const consumerUrl = "https://downloads.example.invalid/Xenix-Consumer-Setup.exe";
    const env = { DB: first.env.DB, XENIX_DOWNLOAD_URL: downloadUrl, XENIX_CONSUMER_DOWNLOAD_URL: consumerUrl };
    const health = await worker.request("/api/health", {}, env);
    assert.equal(health.status, 200);
    const availability = await worker.request("/api/xenix/editions", {}, env);
    assert.deepEqual(await availability.json(), { editions: ["self-hosted", "consumer"] });
    for (const [value, edition, expectedUrl] of [
      [contact.toUpperCase(), undefined, downloadUrl],
      [contact, "consumer", consumerUrl],
    ]) {
      const response = await worker.request("/api/xenix/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ contact: value, edition }),
      }, env);
      assert.equal(response.status, 200, await response.clone().text());
      const payload = await response.json() as { ok: unknown; downloadUrl: unknown };
      assert.equal(payload.ok, true);
      assert.equal(payload.downloadUrl, expectedUrl);
    }
    const unavailable = await worker.request("/api/xenix/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ contact, edition: "headless" }),
    }, env);
    assert.equal(unavailable.status, 404);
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
