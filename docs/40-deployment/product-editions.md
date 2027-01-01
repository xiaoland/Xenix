# Build and Run the Xenix Editions

Each target in `release.toml` is built from one Git revision. The Windows editions share the PyInstaller and Velopack recipes and select separate desktop entries. Headless uses a Linux amd64 image with the shared analysis dependencies and HTTP server.

```sh
pdm run build-edition self-hosted
pdm run build-edition consumer
pdm run build-edition headless --export-image
```

The build defaults to `HEAD`. Commit changes first or select another Git revision using `--ref`. Each result goes under `dist/editions/<edition>/<commit-prefix>`, or an empty directory specified with `--output`. `build.json` reports the exact source commit, version, platform and image tag where applicable. The Build Xenix editions workflow can build any target independently and retain its artifacts without publishing them.

三种发行版共用源代码和分析引擎，按入口与运行配置隔离。官网只分发消费版。自托管桌面保留本地供应商配置和按构建设置的试用锁。消费版使用托管服务，启动不读取或写入试用锁，也不因安装天数停用，本地工作与账户额度独立。Headless 使用独立 HTTP 服务和数据卷。

桌面应用默认使用不同的数据目录。手工指定相同的 `XENIX_APP_HOME` 会覆盖这一默认隔离。两个桌面版本的安装标识、Windows 渠道、Mac Bundle ID 和更新路径分别独立。Windows 发布开关与官网切换见 [发行版隔离](windows-distribution.md#发行版隔离与官网切换)。

## Desktop builds

Apple 芯片和 Intel Mac 的自托管版与消费版构建、凭据和分发限制见 [macOS 桌面版](macos-distribution.md)。

Windows candidates include a separate `knowledge-vector/` directory. Publish the exact ZIP named by the embedded catalog under the edition’s configured HTTPS release origin before exposing Setup or its update feed. The application verifies the downloaded archive and files, activates them on the first eligible vector operation, and reuses the compatible installation offline. A consumer build without a deployed API and update origin is for local testing only. Both desktop editions share the [advisory Setup size target](windows-distribution.md).

Use Windows with the pinned Python, PDM and .NET SDK. When available, the build reuses the validated Windows OCR catalog and archive in `dist/knowledge-ocr` or the directory passed with `--ocr-dir`. The Windows packaging scripts run the established packaged smoke before creating each installer. Both Windows editions use the tag workflow described in [Windows Distribution](windows-distribution.md).

Each Windows build creates a fresh virtual environment inside the selected Git snapshot, checks its PDM lock, and exports the default and selected desktop groups with hashes. The build first tries local archives from `build/edition-packages/`. On a cache miss, pip downloads the locked archives with a 30-second socket timeout, four connection retries and four interrupted-download retries. Installation always uses local files and checks their hashes. The locked setuptools wheel builds the jieba and apyori source archives without a separate build environment. CI caches these archives by platform, Python version and lock file.

For a build without PyPI access, copy the entire archive directory from a successful Windows build of the same Python version and lock file. Run `pdm run build-edition consumer --offline-python --python-packages D:/xenix-packages`, substituting the copied directory. Omitting `--python-packages` reuses the default cache. The offline switch fails on missing or damaged Python archives. Install the pinned host tools and prime the .NET tool cache separately before disconnecting. Never copy an installed virtual environment into the source snapshot.

自托管版与消费版分别使用自己的安装标识和工作区。消费版使用 `dev.lanzhijiang.xenix.consumer` 和 `XenixConsumer`。预演与正式的分发渠道分开，仍属于同一款消费版应用。换渠道前先备份工作区，不能假定两份安装和本地数据互相隔离。

### 预演自动更新

[构建入口](../../.github/scripts/desktop_environment.py) 从同一目标生成 `XENIX_CONSUMER_API_URL`、`XENIX_CONSUMER_GATEWAY_URL` 和 `XENIX_CONSUMER_WEBSITE_URL`。分发包使用独立的业务与网关 HTTPS 地址，客户端直接连接两者。官网承载条款和下载，遥测走业务地址下的 `/telemetry`。切换服务地址需要重打包。模型路由、上游密钥和价格在服务端更新。条款标识由 `website/legal/consumer.html` 与目标的 `purchaseScope` 计算，核对时应同时检查客户端记录和目标官网展示的权益范围。

[桌面预演 CD](../../.github/workflows/desktop-preview-cd.yml) 从 develop 源码构建三种安装包，下载入口和更新源都使用目标清单的 `previewDownloads`。构建版本为下一补丁号加 `-preview.<run_number>.<run_attempt>`，不会改写仓库版本。Mac 使用独立递增的数字构建号。旧版本未内置更新源时，先从对应官网覆盖安装一次。

Windows 按 `win-x64-consumer-<目标名>` 检查 Velopack 完整包，用户确认下载和重启。Mac 按架构读取 Sparkle appcast，环境变量 `XENIX_SPARKLE_PUBLIC_KEY` 随包内置，对应环境密钥 `XENIX_SPARKLE_PRIVATE_KEY` 仅在发布时签名。换密钥前要先规划旧客户端的信任过渡。更新签名与 Apple 公证相互独立。

源码用 `pdm run dev` 或 `pdm run consumer`，并行启动时分别设置 `XENIX_APP_HOME`。本地联调的回环地址见[后端手册](../../backend/README.md#本地联调)。Windows 和 macOS 使用系统凭据存储，恢复登录须向对应服务验证。[桌面边界](../20-prd-tdd/consumer-desktop-boundary.md)说明本地数据、上游处理与可关闭的正文分享。

## Consumer service rollout

- [部署手册](../../infra/consumer/README.md#按变更选择入口)区分首次开通、代码发布、在线配置和灾难恢复。数据库先做兼容的前向迁移，数据回填单独安排。应用回退保留已提交的结构和交易。
- [桌面自动化](../../infra/consumer/README.md#桌面自动化)每次启动临时服务和数据库，接真实邮箱与模型。真实短信及微信付款有独立的人工确认环节。金数据依靠[主动查单](../../infra/consumer/jinshuju/README.md)，部署前核对表单、报价和查看权限，付款后的成功标准是订单履约且积分只记一次。
- 发行前按[上线清单](consumer-readiness.md)核对实际渠道和恢复证据。按需安装 OCR 还需在安装包内验证下载、完整性和激活后离线使用，见[桌面 OCR 生命周期](../20-prd-tdd/consumer-desktop-boundary.md#ocr-自动配置)。

## Headless

Install the Headless dependency group with `pdm sync --prod -G headless` and use `pdm run headless` for local development. Set a random `XENIX_HEADLESS_TOKEN` of at least 24 bytes. HTTP API docs are at `/docs`. Protected calls under `/v1` take the token in the `Authorization: Bearer ...` header.

```sh
docker load -i dist/editions/headless/<commit-prefix>/xenix-headless.tar.gz
docker run --name xenix-headless --env-file .env.headless -p 127.0.0.1:8787:8787 \
  -v xenix-headless-data:/var/lib/xenix xenix-headless:<version>-<commit-prefix>
```

Use a separate persistent volume for each workspace. The service opens one SQLite workspace and allows one server process per data directory. Bind mounts must be writable by container UID 10001. Terminate TLS at the reverse proxy when exposing it remotely. Configure its model provider with the existing `config/ai_settings.json` format under the data directory. The Linux image supports the shared analysis runtime. The separately built Windows OCR runtime has no Linux build in this workflow.

Create a project or conversation under `/v1`. Upload raw CSV, Parquet or Excel bytes to `POST /v1/datasets?filename=sales.csv` and pass returned dataset IDs when posting a conversation turn. Keep the same caller-generated `submission_id` when retrying the same turn. Retrieve saved results through conversation, job and artifact endpoints.
