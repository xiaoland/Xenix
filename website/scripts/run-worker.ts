import { downloadAddress, downloadPaths, type DownloadVariable } from "../src/lib/download";
import { writeFileSync } from "node:fs";
import { DEFAULT_WORKER_PORT, loadLocalDevVars, optionalEnv, requireEnv } from "./env";
import { migrateLocalD1, runWrangler } from "./wrangler";

type Command = "dev" | "dry-run" | "deploy";

const command = process.argv[2] as Command | undefined;
if (!command || !["dev", "dry-run", "deploy"].includes(command)) {
  throw new Error("Usage: tsx scripts/run-worker.ts <dev|dry-run|deploy>");
}

loadLocalDevVars();

const downloadBindings: string[] = [];
for (const key of Object.keys(downloadPaths) as DownloadVariable[]) {
  const value = key === "XENIX_CONSUMER_DOWNLOAD_URL" ? requireEnv(key) : optionalEnv(key);
  if (!value) continue;
  const url = downloadAddress(key, value);
  if (!url) throw new Error(`${key} must point to the HTTPS consumer release at ${downloadPaths[key]}`);
  downloadBindings.push("--var", `${key}:${url}`);
}
const workerName = optionalEnv("XENIX_WORKER_NAME") ?? "xenix-website-api";
const workerRoute = command === "dev" ? undefined : optionalEnv("XENIX_WORKER_ROUTE");
const workerZoneName = optionalEnv("XENIX_WORKER_ZONE_NAME");
const d1DatabaseName = optionalEnv("XENIX_D1_DATABASE_NAME") ?? "xenix-website";
const d1DatabaseId =
  optionalEnv("XENIX_D1_DATABASE_ID") ?? "00000000-0000-0000-0000-000000000000";

if (command === "deploy") {
  requireEnv("XENIX_D1_DATABASE_ID");
  requireEnv("XENIX_D1_DATABASE_NAME");
}

const generatedConfigPath = `.wrangler-worker-${command}.toml`;
const routeBlock = workerRoute
  ? `\nroutes = [\n  { pattern = "${escapeToml(workerRoute)}"${workerZoneName ? `, zone_name = "${escapeToml(workerZoneName)}"` : ""} }\n]\n`
  : "\nworkers_dev = true\n";

writeFileSync(
  generatedConfigPath,
  `name = "${escapeToml(workerName)}"
main = "src/worker/index.ts"
compatibility_date = "2026-03-01"${routeBlock}
[[d1_databases]]
binding = "DB"
database_name = "${escapeToml(d1DatabaseName)}"
database_id = "${escapeToml(d1DatabaseId)}"
migrations_dir = "drizzle"
`,
);

const wranglerArgs =
  command === "dev"
    ? [
        "dev",
        "--local",
        "--ip",
        "127.0.0.1",
        "--config",
        generatedConfigPath,
        ...downloadBindings,
        "--port",
        optionalEnv("WORKER_PORT") ?? DEFAULT_WORKER_PORT,
      ]
    : [
        "deploy",
        "--config",
        generatedConfigPath,
        ...downloadBindings,
        ...(command === "dry-run" ? ["--dry-run", "--outdir", ".worker-build"] : []),
      ];

if (command === "dev") {
  migrateLocalD1(generatedConfigPath);
}
runWrangler(wranglerArgs);

function escapeToml(value: string): string {
  return value.replaceAll("\\", "\\\\").replaceAll('"', '\\"');
}
