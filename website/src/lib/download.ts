/** 官网仅提供消费版。省略平台时默认 Windows。 */
export const editions = ["consumer", "consumer-macos-arm64", "consumer-macos-x86_64"] as const;
export type Edition = (typeof editions)[number];
export const defaultEdition: Edition = "consumer";

// Match the public aliases produced by Native Release, including their edition directory.
export const downloadPaths = {
  XENIX_CONSUMER_DOWNLOAD_URL: "/consumer/Xenix-Setup.exe",
  XENIX_CONSUMER_MAC_PREVIEW_URL: "/macos/consumer",
  XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL: "/macos/consumer/arm64/Xenix.dmg",
  XENIX_CONSUMER_MACOS_X86_64_DOWNLOAD_URL: "/macos/consumer/x86_64/Xenix.dmg",
} as const;
export type DownloadVariable = keyof typeof downloadPaths;

export function downloadAddress(key: DownloadVariable, value?: string): string | undefined {
  const source = value?.trim();
  if (!source || !URL.canParse(source)) return;
  const url = new URL(source);
  if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash) return;
  if (key === "XENIX_CONSUMER_MAC_PREVIEW_URL") url.pathname = url.pathname.replace(/\/+$/, "");
  return url.pathname.endsWith(downloadPaths[key]) ? url.href : undefined;
}

export type EditionsResponse = {
  editions: Edition[];
  previews?: Edition[];
};
export type DownloadRequest = { contact: string; edition?: Edition };
export type DownloadResponse =
  | { ok: true; downloadUrl: string; message: string }
  | {
      ok: false;
      message: string;
      code:
        | "invalid_edition"
        | "missing_download_url"
        | "missing_contact"
        | "invalid_contact"
        | "download_contact_persist_failed";
    };

const DOWNLOAD_CONFIGURATION = {
  consumer: "XENIX_CONSUMER_DOWNLOAD_URL",
  "consumer-macos-arm64": "XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL",
  "consumer-macos-x86_64": "XENIX_CONSUMER_MACOS_X86_64_DOWNLOAD_URL",
} as const satisfies Record<Edition, DownloadVariable>;

export type DownloadTarget = { url: string; preview?: boolean };

export function configuredDownload(env: Partial<Record<DownloadVariable, string>>, edition: Edition): DownloadTarget | null {
  const key = DOWNLOAD_CONFIGURATION[edition];
  if (env[key]?.trim()) {
    const url = downloadAddress(key, env[key]);
    return url ? { url } : null;
  }
  if (edition === defaultEdition) return null;
  const base = downloadAddress("XENIX_CONSUMER_MAC_PREVIEW_URL", env.XENIX_CONSUMER_MAC_PREVIEW_URL);
  if (!base) return null;
  const arch = edition === "consumer-macos-arm64" ? "arm64" : "x86_64";
  return { url: `${base}/${arch}/Xenix.dmg`, preview: true };
}
