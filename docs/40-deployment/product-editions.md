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

The self-hosted target retains its install ID, update channel and default data home. The consumer target uses `dev.lanzhijiang.xenix.consumer`, `win-x64-consumer-stable` and `XenixConsumer` for those identities. Set `XENIX_CONSUMER_API_URL` to the deployed API’s HTTPS origin. Local Windows candidates can use `XENIX_CONSUMER_UPDATE_FEED`. Tagged Windows releases derive the consumer feed from the public OSS origin and edition directory. The fallback API origin is `http://127.0.0.1:8788` for local development. Those variables are public connection settings. Configure the [consumer backend](../../backend/README.md) to hold model and payment credentials.

### 预演自动更新

[桌面预演 CD](../../.github/workflows/desktop-preview-cd.yml) 从 develop 源码构建三种安装包，下载入口和更新源都使用目标清单的 `previewDownloads`。构建版本为下一补丁号加 `-preview.<run_number>.<run_attempt>`，不会改写仓库版本。Mac 使用独立递增的数字构建号。旧版本未内置更新源时，先从对应官网覆盖安装一次。

Windows 按 `win-x64-consumer-<目标名>` 检查 Velopack 完整包，用户确认下载和重启。Mac 按架构读取 Sparkle appcast，环境变量 `XENIX_SPARKLE_PUBLIC_KEY` 随包内置，对应环境密钥 `XENIX_SPARKLE_PRIVATE_KEY` 仅在发布时签名。换密钥前要先规划旧客户端的信任过渡。更新签名与 Apple 公证相互独立。

For source development, `pdm run dev` starts the self-hosted workbench and `pdm run consumer` starts the consumer workbench. Use different `XENIX_APP_HOME` values when running them side by side. A remembered Windows session must use Windows user credentials scoped to the backend origin and account. Validate the session with the service before restoring account access. Analysis conversations, datasets, trained models and analysis results stay on the device.

## Consumer service rollout

The [hosted consumer ADR](../20-prd-tdd/adr/0010-hosted-consumer-commerce-and-gateway.md) defines the new service boundary. The sections below describe the target rollout. The service commands and settings are in the [backend README](../../backend/README.md). Self-hosted and Headless are frozen for this rollout.

- Only the consumer desktop connects to the consumer backend. The website remains independent and handles downloads. Target production consumer API traffic uses HTTPS. Backend environments own their PostgreSQL credentials, login delivery and WeChat credentials, payment keys and callback configuration, and upstream model secrets. Configure the deployed callback origin together with its channel credentials. Keep development, preview and production state and credentials separate.
- Use PostgreSQL in Docker under the designated WSL host `wsl.win-ws.localhost` for local integration. Reserve a consumer-specific container name, published port and database. Use `xenix-credits-dev-pg` on port `55492` for the Windows development environment. The CI database is separate. Use only the dedicated development or disposable test database, with separate app homes for each edition. Consult the [current backend startup commands](../../backend/README.md#本地联调) for the implemented steps.
- Development and CI select isolated test doubles for SMS, email, WeChat login and payment. Production deploys real adapters after account, domain, signature and callback checks. Never expose the double control plane or its signing keys in a deployed consumer environment serving customers.
- Apply backend migrations as a release operation before serving clients that depend on the new contract. Before cutting over an environment with existing data, inventory existing accounts, balances and Stripe state, back up PostgreSQL and rehearse compatibility, reconciliation and restore or forward repair. Capture the account, ledger and order totals before and after. Keep each edition's release and update identity independent.
- Protect logs, tracing, and proxy capture according to the [AI gateway privacy contract](../20-prd-tdd/consumer-ai-gateway.md#隐私与独立部署). Monitor database readiness, unresolved payment and refund reconciliation and overdue wallet reservations. A downstream model or payment outage can disable that capability while local desktop work continues.
- Include the ADR 0009 verified OCR bundle in the consumer release artifact set. The consumer desktop installs it on OCR demand. Verify the configured immutable source, integrity and offline use after activation in a packaged install. [Desktop OCR lifecycle](../20-prd-tdd/consumer-desktop-boundary.md#ocr-自动配置)

### Consumer launch decisions

Development offers, model rates, signup credits, and expiry periods are test data. Decide the production values and publish the billing rules before enabling paid access.

- Confirm provider ownership, supported sign-in regions, recovery and account migration support, and the cutoff for previous desktop versions. Confirm whether shared Windows accounts require separate workspaces before making privacy commitments.
- Verify upstream data handling, model limits, embedding compatibility, final usage on interrupted streams and the cost of bulk indexing. Align the user-facing disclosures with those results.
- Confirm renewal timing, the available plan families, and how customers request refunds. Decide how support reconciles used or expired credits, later plan periods, and refunds issued directly by the channel.

## Headless

Install the Headless dependency group with `pdm sync --prod -G headless` and use `pdm run headless` for local development. Set a random `XENIX_HEADLESS_TOKEN` of at least 24 bytes. HTTP API docs are at `/docs`. Protected calls under `/v1` take the token in the `Authorization: Bearer ...` header.

```sh
docker load -i dist/editions/headless/<commit-prefix>/xenix-headless.tar.gz
docker run --name xenix-headless --env-file .env.headless -p 127.0.0.1:8787:8787 \
  -v xenix-headless-data:/var/lib/xenix xenix-headless:<version>-<commit-prefix>
```

Use a separate persistent volume for each workspace. The service opens one SQLite workspace and allows one server process per data directory. Bind mounts must be writable by container UID 10001. Terminate TLS at the reverse proxy when exposing it remotely. Configure its model provider with the existing `config/ai_settings.json` format under the data directory. The Linux image supports the shared analysis runtime. The separately built Windows OCR runtime has no Linux build in this workflow.

Create a project or conversation under `/v1`. Upload raw CSV, Parquet or Excel bytes to `POST /v1/datasets?filename=sales.csv` and pass returned dataset IDs when posting a conversation turn. Keep the same caller-generated `submission_id` when retrying the same turn. Retrieve saved results through conversation, job and artifact endpoints.
