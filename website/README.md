# Xenix Website

官网只提供消费版。正式官网的 Windows 安装包指向发布目录下的 `consumer/Xenix-Setup.exe`。旧自托管和 Headless 变量不再生效。

Mac 预览版使用 `XENIX_CONSUMER_MAC_PREVIEW_URL`，指向已验证的 `macos/consumer` 目录。正式版按架构优先，未配置的平台自动隐藏。详见 [Mac 分发](../docs/40-deployment/macos-distribution.md)。

Standalone Xenix website for Cloudflare Pages plus a Cloudflare Worker API.
The root path `/` is the public Xenix homepage.

## 官网下载

首页构建时写入当前环境的下载地址。Windows x64 和能识别架构的 Mac 直接下载安装包。部分 Mac 浏览器统一报告 MacIntel，此时让用户自行选择芯片。手机和平板可以选择版本或复制链接。设备信息仅在本地用于选择安装包。

下载不再提交手机号或邮箱，也不需要调用 Worker。旧站的下载 API 和 D1 表继续兼容此前版本，保留既有数据。官方 Google Material Icons 的 SVG 取自 [固定版本](https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7/src)，按需原样打包，随站点分发 [Apache 2.0 许可证](public/material-icons-license.txt)。

## 消费版预演

进入 develop 或 main 的 PR 会运行 Website CI。develop → main 候选完成服务与桌面交付后，Website rehearsal CD 独立安装依赖并构建，按 `CONSUMER_REHEARSAL_TARGET` 指定的部署清单创建 Cloudflare 静态资源 Worker 和自定义域名。无需运行 API 或绑定 D1。基于 main 的 Version PR 合并后，官网版本变化且正式发布开关开启时才发布 Pages。

- 官网和桌面端按同一份环境清单分发。部署清单的 `website` 指定域名和 Worker，`previewDownloads` 指定三种消费版安装包的 OSS 位置。Consumer desktop preview CD 重新打包后更新这些固定地址，用户直接在对应环境的官网下载安装。正式站沿用 Native Release 发布的公开地址。
- 部署环境需要 `LEGAL_PROVIDER`、`LEGAL_ADDRESS`、`LEGAL_CONTACT`。预演站使用正式拟定价格和条款审阅稿。正式商用下载由单独的生效日期开关控制。
- 设置 `XENIX_TARGET` 后，`pnpm exec tsx scripts/rehearsal.ts build` 构建官网和条款、验证静态资源并执行 Wrangler dry run。只有 deploy 步骤拿 Cloudflare 凭证。发布后核对公网首页、协议及禁止索引标识。
- 设计变量见 `src/variables.css`。可下载的门店月报见 `public/examples/store-sales.csv`，更改数据时同步更新对应的演示。

## 首页素材

首页和独立的 [界面图库](gallery/index.html) 从 [同一份目录](scripts/gallery.ts) 选用图片和录屏。Windows 上先在仓库根目录执行 `pdm run prepare` 和 `pdm run ui-record website/public/gallery/desktop`。在其他机器预览可以将对应提交的 `gallery-<SHA>` 解压到同一路径。生成文件不入库。

- [会话节选](../scripts/ui_lab/sessions) 取自开发版的客户分群、客户价值、客户流失预测三个案例。UI Lab 使用当前代码离屏渲染 Qt 主窗口。原分群图已不可用，按保留的聚合结果和 Vega-Lite 规格重新生成图表，再由客户端展示。录屏按操作设置帧间隔，不代表真实推理耗时。
- 互动回答在真实的 AnswerPanel 上操作。预算和退款使用 [UI 示例](../tests/ui/fixtures/answers)，门店排名取自门店月报。窄版单独录制。每次采集输出 manifest.json，记录提交、平台、Qt、后端、案例、输入摘要、图片尺寸和文件摘要。
- PR 和每次官网 CD 分别运行 Windows 采集，官网 CD 只接收本次运行的输出。构建后 `pnpm run verify:dist` 验证版本、输入、素材和 APNG。Website CI 额外用 Chrome 运行 `pnpm run capture`，也可以通过 CHROME_PATH 指定本地浏览器。
- 应用以外的插图和指南仍在 `public/images/xenix/`。
- `macos-first-open.png` 是官网和未公证 DMG 共用的 Mac 首次打开图解。真机截图和制作说明见 [Mac 分发](../docs/40-deployment/macos-distribution.md#未公证的-mac-消费版)。
- `discover.avif`、`product.avif` 和 `business.avif` 为本页单独生成的纸艺插图，分别对应了解世界、数据即产品、数据驱动业务。应用图标来自桌面端 `src/xenix/resources/app-icon.svg`。

## 独立版本

官网的版本来源是 `website/package.json`。提交 `website` 变更片段后，Knope 在 Version PR 中计算官网版本并更新 `website/CHANGELOG.md`。进入 develop 和 main 的 PR 运行官网 CI，develop 到 main 的 PR 触发独立预演 CD。正式站仅在 main 上官网版本变化且官网 CI 通过时由自己的 CD 构建和发布。单独调整依赖、桌面端或消费后端发版均不会连带发版官网。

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
