# Xenix Website

官网只提供消费版。Windows 安装包指向发布目录下的 `consumer/Xenix-Setup.exe`。旧自托管和 Headless 变量不再生效。

Mac 预览版使用 `XENIX_CONSUMER_MAC_PREVIEW_URL`，指向已验证的 `macos/consumer` 目录。正式版按架构优先，未配置的平台自动隐藏。详见 [Mac 分发](../docs/40-deployment/macos-distribution.md)。

Standalone Xenix website for Cloudflare Pages plus a Cloudflare Worker API.
The root path `/` is the public Xenix homepage.

## Required Runtime Configuration

`XENIX_CONSUMER_DOWNLOAD_URL` is required. It has no default value by design.

## Local development

```sh
cp .env.example .dev.vars
pnpm install --frozen-lockfile
pnpm run dev:worker
```

In a second terminal in `website/`, run `pnpm run dev`. Vite proxies same-origin `/api` requests to the loopback Worker. `WORKER_PORT` in `.dev.vars` selects the port for both processes and defaults to `8787`.

`dev:worker` applies the checked-in migrations to local D1 before listening. The state persists in this checkout under `.wrangler/state/`. The example download URL is a local rehearsal fixture.

## Deployment configuration

Production GitHub Actions variables:

- `XENIX_CONSUMER_DOWNLOAD_URL`
- `XENIX_PAGES_PROJECT_NAME`
- `XENIX_WORKER_NAME`
- `XENIX_WORKER_ROUTE`, for example `example.com/api/*`
- `XENIX_D1_DATABASE_NAME`
- `XENIX_D1_DATABASE_ID`
- `CLOUDFLARE_WORKERS_SUBDOMAIN`, required for preview Worker URLs

Production GitHub Actions secrets:

- `CLOUDFLARE_ACCOUNT_ID`
- `CLOUDFLARE_API_TOKEN`

Optional variables:

- `VITE_API_ORIGIN`: set when the page should call a Worker origin instead of same-origin `/api`.
- `VITE_SITE_URL`: public site origin used by future metadata expansion.
- `XENIX_PREVIEW_WORKER_PREFIX`: preview Worker prefix. Defaults to `xenix-website`.
- `XENIX_WORKER_ZONE_NAME`: Cloudflare zone name for the Worker route when Wrangler cannot infer it.

## D1

Create a D1 database, then configure its name and id in GitHub Actions variables.

Apply migrations before production traffic:

```sh
pnpm run build:worker
pnpm exec wrangler d1 migrations apply "$XENIX_D1_DATABASE_NAME" --remote --config .wrangler-worker-dry-run.toml
```

## Checks

```sh
XENIX_CONSUMER_DOWNLOAD_URL="https://downloads.example.invalid/consumer/Xenix-Setup.exe" pnpm run check
pnpm run smoke:download
```

`check` verifies types, the site output, and the Worker bundle. `smoke:download` uses an isolated temporary D1, applies the production migration definitions locally, calls the download handler, and verifies that one contact survives reopening the database. Website CI runs both with a fixture URL. The deployment workflows validate their own configured URL.
