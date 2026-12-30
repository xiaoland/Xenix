import assert from "node:assert/strict";
import test from "node:test";
import { recommendedEdition, type Device } from "../src/lib/platform";
import { configuredDownload } from "../src/lib/download";
import { installersFor } from "./target";

const desktop = (platform: string, architecture?: string): Device => ({
  platform, maxTouchPoints: 0, userAgent: "",
  userAgentData: { platform, mobile: false, async getHighEntropyValues() { return { architecture }; } },
});

test("Windows x64 与两种 Mac 选择对应的公开安装包", async () => {
  assert.equal(await recommendedEdition(desktop("Windows", "x86")), "consumer");
  assert.equal(await recommendedEdition(desktop("macOS", "arm")), "consumer-macos-arm64");
  assert.equal(await recommendedEdition(desktop("macOS", "x86")), "consumer-macos-x86_64");
  assert.equal(await recommendedEdition({ platform: "Win32", userAgent: "Windows NT 10.0; Win64; x64", maxTouchPoints: 0 }), "consumer");
});

test("MacIntel 不足以判断芯片，不给手机和平板自动下载电脑安装包", async () => {
  const safari = { platform: "MacIntel", userAgent: "Macintosh; Intel Mac OS X", maxTouchPoints: 0 };
  const refused = desktop("macOS");
  refused.userAgentData!.getHighEntropyValues = async () => { throw new Error("Denied"); };
  for (const device of [
    safari, refused, desktop("Windows", "arm"), desktop("Linux", "x86"), desktop("Android", "arm"),
    { ...desktop("macOS", "arm"), maxTouchPoints: 5 },
    { ...safari, userAgent: "iPhone; CPU iPhone OS like Mac OS X Mobile" },
  ]) assert.equal(await recommendedEdition(device), undefined);
});

test("正式站按架构优先使用已发布的安装包", () => {
  const base = "https://downloads.example.invalid/macos/consumer";
  const env = {
    XENIX_CONSUMER_MAC_PREVIEW_URL: base,
    XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL: base + "/arm64/Xenix.dmg",
    XENIX_CONSUMER_DOWNLOAD_URL: "https://downloads.example.invalid/preview/Xenix-Consumer-Setup.exe",
  };
  assert.deepEqual(configuredDownload(env, "consumer-macos-arm64"), { url: base + "/arm64/Xenix.dmg" });
  assert.deepEqual(configuredDownload(env, "consumer-macos-x86_64"), { url: base + "/x86_64/Xenix.dmg", preview: true });
  assert.equal(configuredDownload(env, "consumer"), null);
});

test("预演站只使用同一部署清单的三种安装包，正式站沿用正式发行地址", () => {
  const env = {
    XENIX_CONSUMER_DOWNLOAD_URL: "https://releases.example.org/consumer/Xenix-Setup.exe",
    XENIX_CONSUMER_MAC_PREVIEW_URL: "https://releases.example.org/macos/consumer",
  };
  const files = { windows: "Desktop.exe", "macos-arm64": "Apple.dmg", "macos-x86_64": "Intel.dmg" };
  const target = {
    rehearsal: true as const,
    website: { host: "trial.example.org", worker: "trial-site" },
    previewDownloads: { bucket: "trial-files", region: "cn-shenzhen", prefix: "builds/team", files },
  };
  const root = "https://trial-files.oss-cn-shenzhen.aliyuncs.com/published/builds/team/";
  assert.deepEqual(installersFor(target, env), {
    consumer: { url: root + "Desktop.exe" },
    "consumer-macos-arm64": { url: root + "Apple.dmg", preview: true },
    "consumer-macos-x86_64": { url: root + "Intel.dmg", preview: true },
  });
  assert.deepEqual(installersFor(target, {}), installersFor(target, env));
  assert.deepEqual(installersFor({ rehearsal: false }, env), installersFor(undefined, env));
  assert.equal(installersFor({ rehearsal: false }, env).consumer.url, env.XENIX_CONSUMER_DOWNLOAD_URL);
  files["macos-arm64"] = "";
  assert.throws(() => installersFor(target, env), /Invalid installer/);
});
