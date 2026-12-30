import type { Edition } from "./download";

export interface Device {
  readonly platform: string;
  readonly userAgent: string;
  readonly maxTouchPoints: number;
  readonly userAgentData?: {
    platform: string;
    mobile: boolean;
    getHighEntropyValues?(keys: string[]): Promise<{ architecture?: string; bitness?: string }>;
  };
}

export async function recommendedEdition(device: Device): Promise<Edition | undefined> {
  const hints = device.userAgentData;
  const platform = hints?.platform || device.platform;
  const isMac = /^Mac/i.test(platform);
  if (hints?.mobile || /Android|iPhone|iPad|iPod|Mobile/i.test(device.userAgent) ||
      (isMac && device.maxTouchPoints > 1)) return;
  if (!isMac && !/^Win/i.test(platform)) return;

  let cpu;
  try {
    cpu = await hints?.getHighEntropyValues?.(["architecture", "bitness"]);
  } catch {
    // Browser policy can withhold CPU hints. Keep the platform picker available.
  }
  if (cpu?.bitness === "32") return;
  if (!isMac) {
    if (/^(arm|arm64)$/i.test(cpu?.architecture ?? "") || /Windows (?:NT .+; )?ARM/i.test(device.userAgent)) return;
    return "consumer";
  }
  // Safari on Apple Silicon can report "Intel Mac" and MacIntel. Neither identifies the chip.
  if (cpu?.architecture === "arm" || cpu?.architecture === "arm64") return "consumer-macos-arm64";
  if (cpu?.architecture === "x86" || cpu?.architecture === "x86_64") return "consumer-macos-x86_64";
}
