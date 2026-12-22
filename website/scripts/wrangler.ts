import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const require = createRequire(import.meta.url);
const entry = join(dirname(require.resolve("wrangler/package.json")), "bin", "wrangler.js");

export function runWrangler(args: string[], stdin: "inherit" | "ignore" = "inherit"): void {
  execFileSync(process.execPath, [entry, ...args], { stdio: [stdin, "inherit", "inherit"] });
}

export function migrateLocalD1(configPath: string, persistTo?: string): void {
  const args = ["d1", "migrations", "apply", "DB", "--local", "--config", configPath];
  if (persistTo !== undefined) {
    args.push("--persist-to", persistTo);
  }
  runWrangler(args, "ignore");
}
