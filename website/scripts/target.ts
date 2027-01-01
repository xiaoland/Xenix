import { readFileSync } from "node:fs";
import { configuredDownload, editions, type DownloadTarget, type DownloadVariable, type Edition } from "../src/lib/download";

type Rehearsal = {
  rehearsal: true;
  website: { host: string; worker: string };
  previewDownloads: {
    bucket: string;
    region: string;
    prefix: string;
    files: Record<"windows" | "macos-arm64" | "macos-x86_64", string>;
  };
};

type Target = (Rehearsal | { rehearsal: false; website?: { host: string } }) & {
  purchaseScope?: "environment" | "account";
};

export function readTarget(name: string): Target {
  if (!/^[a-z][a-z0-9-]*$/.test(name)) throw new Error("Invalid target name");
  const target = JSON.parse(readFileSync(`../infra/consumer/targets/${name}.json`, "utf8"));
  if (target.name !== name || typeof target.rehearsal !== "boolean") throw new Error("Invalid deployment target");
  return target;
}

// Consumer desktop preview CD publishes these aliases and verifies the actual files.
function rehearsalInstallers({ bucket, region, prefix, files }: Rehearsal["previewDownloads"]) {
  if (![bucket, region].every((part) => /^[a-z0-9-]+$/.test(part)) ||
      !prefix.split("/").every((part) => /^[a-zA-Z0-9_-]+$/.test(part))) {
    throw new Error("Invalid desktop distribution location");
  }
  const base = `https://${bucket}.oss-${region}.aliyuncs.com/published/${prefix}/`;
  function file(name: string, suffix: string) {
    if (!name || /[\\/]/.test(name) || !name.endsWith(suffix)) throw new Error(`Invalid installer: ${name}`);
    return base + encodeURIComponent(name);
  }
  return {
    consumer: { url: file(files.windows, ".exe") },
    "consumer-macos-arm64": { url: file(files["macos-arm64"], ".dmg"), preview: true },
    "consumer-macos-x86_64": { url: file(files["macos-x86_64"], ".dmg"), preview: true },
  } satisfies Record<Edition, DownloadTarget>;
}

export function installersFor(target: Target | undefined, env: Partial<Record<DownloadVariable, string>>) {
  if (target?.rehearsal) return rehearsalInstallers(target.previewDownloads);
  return Object.fromEntries(editions.flatMap((edition) => {
    const download = configuredDownload(env, edition);
    return download ? [[edition, download]] : [];
  }));
}
