import assert from "node:assert/strict";
import test from "node:test";
import { recommendedEdition, type Device } from "../src/lib/platform";
import { configuredDownload } from "../src/lib/download";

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

test("Mac 正式包按架构覆盖预览包，不使用内测目录", () => {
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
