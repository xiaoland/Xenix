# Xenix Website

官网提供个人版下载。下载区的企业服务入口和消费版设置均指向独立的企业版页面，咨询邮件发送到构建时配置的 LEGAL_CONTACT。正式官网的 Windows 安装包指向发布目录下的 `consumer/Xenix-Setup.exe`。旧自托管和 Headless 变量不再生效。

Mac 预览版使用 `XENIX_CONSUMER_MAC_PREVIEW_URL`，指向已验证的 `macos/consumer` 目录。正式版按架构优先，未配置的平台自动隐藏。详见 [Mac 分发](../docs/40-deployment/macos-distribution.md)。

Standalone Xenix website for Cloudflare Pages plus a Cloudflare Worker API.
The root path `/` is the public Xenix homepage.

## 官网下载

首页构建时写入当前环境的下载地址。Windows x64 和能识别架构的 Mac 直接下载安装包。部分 Mac 浏览器统一报告 MacIntel，此时让用户自行选择芯片。手机和平板可以选择版本或复制链接。设备信息仅在本地用于选择安装包。

下载不再提交手机号或邮箱，也不需要调用 Worker。旧站的下载 API 和 D1 表继续兼容此前版本，保留既有数据。官方 Google Material Icons 的 SVG 取自 [固定版本](https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7/src)，按需原样打包，随站点分发 [Apache 2.0 许可证](public/material-icons-license.txt)。

## 消费版预演

进入 develop 或 main 的 PR 会运行 Website CI。develop → main 候选完成服务与桌面交付后，Website rehearsal CD 独立安装依赖并构建，按 `CONSUMER_REHEARSAL_TARGET` 指定的部署清单创建 Cloudflare 静态资源 Worker 和自定义域名。无需运行 API 或绑定 D1。基于 main 的 Version PR 合并后，官网版本变化且正式发布开关开启时才发布 Pages。

- 官网和桌面端按同一份环境清单分发。部署清单的 `website` 指定域名和 Worker，`previewDownloads` 指定三种消费版安装包的 OSS 位置。Consumer desktop preview CD 重新打包后更新这些固定地址，用户直接在对应环境的官网下载安装。正式站沿用 Native Release 发布的公开地址。
- 部署环境需要 `LEGAL_PROVIDER`、`LEGAL_ADDRESS`、`LEGAL_CONTACT`。预演站显示内部预览提示和条款审阅稿。商品价格由客户端实时查询，官网与条款版本不携带价格。正式商用下载由单独的生效日期开关控制。
- 设置 `XENIX_TARGET` 后，`pnpm exec tsx scripts/rehearsal.ts build` 构建官网和条款、验证静态资源并执行 Wrangler dry run。只有 deploy 步骤拿 Cloudflare 凭证。发布后核对公网首页、企业版、软件截图、协议及禁止索引标识。
- 设计变量见 `src/variables.css`。可下载的门店月报见 `public/examples/store-sales.csv`，更改数据时同步更新对应的演示。

## 页面与搜索

- 页头、页脚、规范地址、分享卡片和结构化数据由 [site.ts](scripts/site.ts) 在构建时写入各页。标题和描述写在页面自己的 `<title>` 和 `description` 里。
- 可见的问答使用 `<div class="qa">`，构建时同步生成 FAQ 结构化数据和 `llms.txt`。
- [discovery.ts](scripts/discovery.ts) 按 `dist` 里的实际页面生成 `sitemap.xml`、`robots.txt` 和 `llms.txt`。预演站仍禁止索引。`404.html` 让不存在的地址返回 404，不再显示首页。
- [专家顾问](experts/index.html)的阵容写在 [lineup.ts](experts/lineup.ts)，只填写本人同意公开的真实资料。名单为空时不显示这一段。商学院的数据取自页面所列的官方简介，更新时一并核对。咨询入口在客户端，官网不收集咨询。
- [常见问题](faq/questions.ts)一问一页，按主题聚合，页面由 [faq.ts](scripts/faq.ts) 在构建时生成。问题用搜索联想里的真实问法，同一问题的其他问法写进 `also`，不另开页面。答案第一段直接回答，并作为搜索描述。
- 分享图 `public/images/xenix/share.png` 由 [share.html](scripts/share.html) 按 1200×630 截取。

## 首页素材

首页和独立的 [软件截图](gallery/index.html) 从 [同一份目录](scripts/gallery.ts) 选用图片和录屏。Windows 上先在仓库根目录执行 `pdm run prepare` 和 `pdm run ui-record website/public/gallery/desktop`。在其他机器预览可以将对应提交的 `gallery-<SHA>` 解压到同一路径。截图和 APNG 不提交到源码分支。

- [会话节选](../scripts/ui_lab/sessions) 取自开发版的客户分群（633）、堂食销售清洗（656）、模拟餐饮评论（624）和流失预测（655）。UI Lab 使用当前客户端离屏渲染 Qt 主窗口。分群图和评论词云按保留的聚合结果和绘图参数重绘。清洗明细仅展示去重后前七行的菜品大类、销售方式和品项名称。预测任务展示三个模型的训练与评估记录。录屏按操作设置帧间隔，不代表真实推理耗时。
- “客户价值分析”用 [开发版会话 598 的消息 1107 和原始附件](../scripts/ui_lab/sessions/value-input.json) 重新开一个对话。首轮只发原话和工作簿，第二轮是为演示添加的追问。录像只取第二轮最终答复的流式预览和最终呈现，跳过模型等待和工具执行。每个前缀记录发出时刻和长度，非前缀修订存原文。
- 互动回答在真实的 AnswerPanel 上操作。预算和退款使用 [UI 示例](../tests/ui/fixtures/answers)，门店排名取自门店月报。窄版单独录制。每次采集输出 manifest.json，记录提交、平台、Qt、后端、案例、输入摘要、图片尺寸和文件摘要。
- PR 和每次官网 CD 分别运行 Windows 采集，官网 CD 只接收本次运行的输出。构建后 `pnpm run verify:dist` 验证版本、输入、素材和 APNG。Website CI 额外用 Chrome 运行 `pnpm run capture`，也可以通过 CHROME_PATH 指定本地浏览器。截图检查以读者能完成的操作为准，例如切换案例时画面确实更换，播放录屏时画面持续变化。调整文案、标题写法或联系方式本身不应阻断发布。
- 应用以外的插图和指南仍在 `public/images/xenix/`。
- `macos-first-open.png` 是官网和未公证 DMG 共用的 Mac 首次打开图解。真机截图和制作说明见 [Mac 分发](../docs/40-deployment/macos-distribution.md#未公证的-mac-消费版)。
- `discover.avif`、`product.avif` 和 `business.avif` 为首页单独生成的纸艺插图，分别对应了解世界、数据即产品、数据驱动业务。`judgment.avif`、`mentors.avif` 和 `inside.avif` 用于专家顾问，`branch.avif`、`promotion.avif`、`commission.avif`、`stock.avif` 用于专家页的四项研究，`questions.avif` 用于常见问题，风格一致。`gdufs-library.avif` 裁切自 Wikimedia Commons 的[广外图书馆](https://commons.wikimedia.org/wiki/File:广外图书馆.jpg)（lovelybaby，CC BY-SA 4.0），使用时须保留页面上的署名，裁切后的图片沿用同一许可。Vite 从[共享标志目录](../src/xenix/resources/logo/README.md)复制标准浅底稿用于页头，复制小尺寸浅底和深底稿用于网站图标。修改源稿后重新生成导出并重启开发服务。

## 独立版本

官网的版本来源是 `website/package.json`。提交 `website` 变更片段后，Knope 在 Version PR 中计算官网版本并更新 `website/CHANGELOG.md`。进入 develop 和 main 的 PR 运行官网 CI，develop 到 main 的 PR 触发独立预演 CD。[正式发布](../.github/workflows/production.yml)由 Version PR 合并触发，开启正式发布开关且官网版本变化时，由官网 CD 自行构建和发布。单独调整依赖、桌面端或消费后端发版均不会连带发版官网。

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

- `VITE_SITE_URL`: public site origin for canonical addresses and the sitemap. A deployment target with `website.host` takes precedence.
- `XENIX_ANALYTICS_URL`: origin of the [statistics service](../infra/website-analytics/README.md). Visits are not counted without it.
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

## 何时重新调用模型

[Website CI](../.github/workflows/website-ci.yml) 在 develop 进入 main 的 PR 上比较生成输入。计算范围见 [stream_case.py](../scripts/ui_lab/stream_case.py)，包含 Agent 和工具、LLM、系统提示、GenUI 协议、采集代码、默认模型 ID、消息和 Excel 内容。只改 Qt、官网或录制动作时，不为图库调用模型。普通分支的 PR 也用库中已核对的 fixture。

生成输入变化时，CI 在 develop 的指定提交上用自动化专用百炼凭据运行桌面 Agent。需要主动更新供应商同名模型时可以手动运行 Website CI，选择 develop 并填写当前完整提交号。从 `model-review-<SHA>` 查看候选画面。读取 `model-stream-<SHA>` 中的 value-stream.json，核对原话、两轮回答、实际 Token 用量和工作簿计算结果。先从原始工作簿独立计算关键指标，核对筛选范围、分母、单位及比较基准。再逐项对照回答、图表和交互后的数值。画面能播放仍可能给出错误结论。候选不符时保留上次核准的回放，记录输入、模型和差异，不手改模型回答。确认结果、画面和交互后将这份 JSON 提交到 scripts/ui_lab/sessions。后续 PR 和 CD 用同一份已核对的输入各自录制。CD 不取 CI 的截图或候选回答。

审阅时先看 manifest 的 revision 确认录制提交。模型回放的 origin 另列 generationRevision、run、model 和 generationKey。current 为 false 表示作为演示的历史输出尚未更新到当前生成逻辑，不能据此判断新模型的行为。图表、交互和数值还需看实际画面。

[首次采集](https://github.com/xiaoland/Xenix/actions/runs/52804657033) 的追问产生了三条建议回复，未生成切换图表。工作簿中客户价值介于 1135 和 1508 的有 64 人，共 128 人，模型称为“大多数”不准确。图库展示原答，这段演示仅用于观察流式回答和追问的呈现。
