# Contributing

## Workflow

1. Follow the repository [`AGENTS.md`](AGENTS.md) and the nearest local `AGENTS.md` for the files being changed. If SVC is installed, browse additional working-method guidance with `svc lookup`; local setup and verification do not require it.
2. Identify the canonical owner through the [documentation index](docs/index.md) before changing product, architecture, unit, or runtime truth.
3. Keep changes explicit and local to the owning surface. Update durable docs when a verified contract, guarantee, operation, or recovery path changes.

## Branch Promotion and Release

- `develop` is the mutable integration line. An ordinary push to `develop` does not run Native CI.
- Promote accepted work through one same-repository GitHub PR from `automation/versions` (develop plus Knope’s version commit) to `main`. The required checks are `Native CI` and `Consumer backend checks`. Native CI runs the [consumer journey](infra/consumer/README.md#桌面自动化) against a disposable Linux stack built from the candidate and runs native checks on Windows.
- Do not locally merge `develop` into `main` and push the result. Do not open feature-branch PRs directly to `main`.
- A merged promotion makes its resulting `main` state release-eligible. With production enabled, a desktop version change triggers automatic tagging. For an explicitly requested manual recovery follow the [Windows release procedure](docs/40-deployment/windows-distribution.md#one-tag-release-procedure).
- A release tag may select the current or an older eligible promotion result. After creating the local tag and before pushing it, run `pdm run release-identity --require-tag --require-promotion --repository xiaoland/Xenix`. The remote release workflow repeats this check.
- A historical target must already contain the supported release workflow and protocol. Because GitHub resolves a push workflow from the tagged ref, the local preflight is the rejection boundary for older pre-protocol commits.
- Never move or delete a pushed release tag. Product corrections use a new version; transient infrastructure failures rerun the unchanged tag.

When monitoring asynchronous workflows such as GitHub Actions, prefer a completion or failure notification when the environment supports one. Otherwise, wait at least 60 seconds between status checks, including checks through different commands or tools; use a longer interval for slow builds and uploads. Batch checks for independent active runs. Notify the user only when a phase changes, an actionable failure or approval requirement appears, or the workflow completes; an unchanged queued/running state is not a progress update. Workflow monitoring is separate from a build or transfer process's own diagnostic heartbeat.

### Change fragments and Version PRs

[项目内的 mise 配置](mise.toml) 固定 Knope 版本，[锁文件](mise.lock) 校验 Linux、Windows 和 Mac 的发行包。首次使用先检查配置，再执行 `mise trust` 和 `mise install github:knope-dev/knope`。日常仍用 `pdm run fragment` 创建片段，`pdm run version-preview` 在本地预览。无需安装全局 Knope。

用户可见改动在 `.changeset/` 添加独立 Markdown 文件。按实际受影响组件声明补丁、功能或不兼容变更。仅内部维护可以没有片段。组件名和版本文件以 [knope.toml](knope.toml) 为准。以下示例只影响后端和桌面，不改变官网版本。

```md
---
backend: minor
desktop: patch
---

支持查看本次调用的积分结算结果。
```

[Version PR](.github/workflows/version-pr.yml) 仅在推送到 develop 的差异包含 `.changeset/*.md` 增删改，或在 develop 手动触发时运行。存在待发片段时，用 Knope 分别生成桌面、后端、官网版本与 CHANGELOG。机器人从最新 develop 添加一个版本提交，维护唯一的 `automation/versions → main` PR。无片段时关闭过时的 PR。普通提交不会刷新候选或重跑发布检查。发布时核对候选版本提交的父提交，如要纳入后续修复，更新对应片段或在 develop 手动运行 Version PR。首次配置需要为本仓库的 GitHub App 授予 Contents 与 Pull requests 读写权限，设置仓库变量 `VERSION_APP_CLIENT_ID` 和密钥 `VERSION_APP_PRIVATE_KEY`。

| 触发条件 | 检查与交付 |
| --- | --- |
| 推送 develop | [后端 CI](.github/workflows/consumer-backend-ci.yml) 运行。API、网关和分析视图[分别发布](infra/consumer/README.md#消费版服务自动发布)，API 和网关按各自输入决定是否重建。桌面相关改动触发[版本构建](.github/workflows/edition-builds.yml)、[Mac 检查](.github/workflows/macos.yml)及[三平台预演下载](.github/workflows/desktop-preview-cd.yml)。官网和发信 Worker 按各自路径触发。 |
| 更新 Version PR | [Native CI](.github/workflows/native-ci.yml) 核对候选父提交的 API、网关和分析 CD，独立环境以候选 SHA 执行端到端流程，Windows 运行原生检查。后端 CI 单独检查。 |
| 人工合并 Version PR 到 main | 合并代表批准正式发布。GitHub App [将 main 合回 develop](.github/workflows/sync-release.yml)，保留合并期间的新提交。冲突时在 develop 解决冲突，勿重置分支。 |
| 推送 main | `CONSUMER_PRODUCTION_READY=true` 时按各自版本变化触发服务、[桌面标签](.github/workflows/native-tag.yml)及[官网生产 CD](.github/workflows/website-deploy-production.yml)，邮件按路径。官网还要求配置下载地址。开关关闭时不得用合并来预演发布，重新打开不会回放过去的 push。 |
| 推送 v* 标签 | [桌面发布](.github/workflows/native-release.yml) 校验标签、版本与晋级 PR。消费版还依赖生产开关和 `XENIX_CONSUMER_RELEASE_ENABLED`，Mac 分发另有发布选项。 |

## Regression Postmortems

Use these cases during the [release review](docs/40-deployment/windows-distribution.md#one-tag-release-procedure). Each entry should tell the Coding Agent when to revisit a failure and where to verify the affected behavior.

| Historical failure | When to revisit | Verification |
| --- | --- | --- |
| A merge dropped Knowledge and Job Center wiring (`185e56d`, `5e858a9`). | Desktop composition, scheduler registration, or main-window navigation changes. | The [desktop acceptance](tests/runtime/test_application_composition.py) imports and retrieves a document through production wiring and opens the Job Center from the main window. |
| Stopping or failing sampling left an idle conversation unable to accept a new message (`503fff6`, `2b599e6`). | Submission admission, cancellation, or model switching changes. | The [Harness acceptance](tests/agent/test_agent_harness_first_slice.py) covers a new submission after Stop and continuation after a terminal failure with a switched model. |
| The Windows cancellation workaround could leave a Mac chat waiting for response headers after Stop ([#140](https://github.com/xiaoland/Xenix/pull/140)). A single local pass missed the race. | Changes to the hosted chat transport or cancellation. | The [gateway tests](tests/runtime/test_consumer_gateway.py) check descriptor ownership and interrupt an in-flight POST before checking the same request ID. Repeat the latter on both Mac architectures when changing cancellation. |
| Reopening Settings could start a duplicate index read when cancellation failed ([#140](https://github.com/xiaoland/Xenix/pull/140)). Immediate assertions missed the queued refresh. | Changes to settings activation, cancellation, or knowledge status polling. | The [settings regression](tests/ui/test_settings_dialog.py) delivers the refresh before releasing the running read, checks stale results and concurrency, and verifies nonblocking shutdown. |
| Native Intel Mac runners produced different Holt-Winters predictions for identical training prefixes with Accelerate wheels ([#140](https://github.com/xiaoland/Xenix/pull/140)). Rosetta did not reproduce the drift. | NumPy, SciPy, statsmodels, or macOS wheel selection changes. | Keep the [tail-variation check](tests/ml/test_ml_forecasting_engine.py) on native Intel. It requires identical forecast and interval digests while validation metrics change. |
| The Windows scenario-switch test counted a hidden draft button pending deferred deletion ([#140](https://github.com/xiaoland/Xenix/pull/140)). | Changes to interactive answer rendering or scenario acceptance. | The [interactive answer tests](tests/ui/test_interactive_answer.py) require one visible draft button and check its emitted text after the switch. |
| Offline PDF text import was broken while packaged smoke only exercised PDF rendering (`f3c6249`). | PDF routing, bundled document dependencies, or worker packaging changes. | The [packaged smoke](src/xenix/services/knowledge_packaged_smoke.py) requires an embedded-text PDF to reach lookup with its page locator through the spawned import worker. |
| A successful evaluation was observed before its completion listener had published the model summary ([#136](https://github.com/xiaoland/Xenix/pull/136)). | Changes to ML task completion or evaluation metadata. | The [forecast lifecycle test](tests/ml/test_ml_forecasting_service.py) waits for the summary and checks its task ID and primary metric against the persisted evaluation result. |
| During the 1.6.4 build, a simultaneous source launch read the frozen update configuration and tried to locate a Velopack installation. | Changes to generated release metadata, package staging or the development launcher. | The [packaging isolation test](tests/release/test_package_app.py) checks the checkout during and after a failed freeze. Run the source smoke alongside a package build to verify both configurations independently. |

Group related commits by failure. For a newly relevant failure, preserve its source references, user impact, triggering change, missed check, and verification result when known. Update the existing entry when the same failure recurs. Keep entries here while they guide future reviews, and maintain current guarantees in their owning specs, tests, or smoke checks.

## Run the Development App

macOS 的双架构虚拟环境、开发启动和安装包验证见 [macOS 桌面版](docs/40-deployment/macos-distribution.md)。

Run code from the changed worktree. Its persistent `.runtime/dev` is the default data directory. When manual acceptance calls for an existing dataset or conversation history, set `XENIX_APP_HOME` to the designated development home or a compatible copy. For a restart, close the previous development instance and wait for it to exit before launching again. VS Code's **PDM: dev** task and **Xenix Native: Debug App** set up the default development environment.

```powershell
$env:XENIX_APP_HOME = Join-Path $PWD.Path '.runtime/dev'
$env:XENIX_ENV = 'development'
pdm run dev
```

Check the startup manifest's `runtime_home` and confirm the main window and expected data are visible before handing it over for manual acceptance. Without an override the launcher uses the [platform default app home](docs/40-deployment/runtime-state.md#locate-and-inspect). Use `pdm run dev --isolated` for a fresh temporary home.

## Development Commands

- Python `3.14.2` is the project and packaged runtime.
- Use PDM `2.26.6` and `pdm sync --only-keep -G :all` to synchronize the project-local virtual environment. Platform selection matters because the Windows CPU and non-Windows distributions of XGBoost share import paths. The weaker `--clean` keeps packages locked for another platform. Follow synchronization with `pdm run prepare` to generate the ignored Skill catalog and compile translations before a first static check.
- `pdm run test` prepares runtime resources and runs the complete offline acceptance portfolio in one process. Pass normal pytest selectors directly, for example `pdm run test tests/ml/test_data_cleaning_service.py -q`; `--direct` remains accepted for existing scripts but does not select a different runner.
- `pdm run test-parallel` runs the same portfolio locally using four workers grouped by file. Each worker can start Qt and ML processes. Use `pdm run test` for constrained machines, single-process diagnosis and the serial CI reference.
- `pdm run test-fast` runs the fast behavioral verification tier (`-m "not slow and not ui_capture"`), covering unit, boundary, contract, service, and pure Qt UI behavioral checks while deferring heavy ML training, subprocess acceptance, and Windows pixel-capture tests to `pdm run test`.
- `pdm run pytest --direct <pytest selectors/options>` runs a focused selection with the same isolated temporary-path setup. The reusable pytest cache lives in the worktree's `.runtime/pytest-cache`, separate from each invocation's temporary files.
- `pdm run test-affected` builds a local `.testmondata` baseline on its first run. Later runs use Python coverage to select affected tests. A change to translations, Skill files, packaged UI resources, fixtures or the build inputs in [the runner](scripts/run_pytest.py) triggers a fresh baseline. `pdm run list-affected` previews the selection. Use the full suite for untracked dependencies such as code running only in child processes. CI always uses full selection on Windows.
- `pdm run lint` runs Ruff over source, tests, and scripts.
- `pdm run typecheck` runs the strict Mypy slice over typed boundary modules.
- `pdm run boundaries` checks imports, module size and test paths in contributor documentation. Pass individual Python or Markdown files for fast local feedback. CI scans the full tree.
- `pdm run check` checks the existing Skill catalog, runs Ruff, boundary checks and Mypy, validates the native OCR lock, then quietly compiles the Python tree. Run `pdm run prepare` explicitly when it reports missing or outdated generated resources. CI follows the same prepare-then-check sequence.
- `pdm run verify` prepares a fresh checkout, runs static checks and the full offline portfolio, then runs isolated desktop smoke. Both `verify` and `feedback` use fixed test discovery, ignore inherited `PYTEST_ADDOPTS` and reject partial or dry runs. Use `pdm run test` for custom selection.
- `pdm run smoke` runs the desktop application in smoke-test mode against the platform default home; combine with `--isolated` to use a fresh temp home.
- `pdm run i18n-extract` and `pdm run i18n-compile` update Qt translations.
- `pdm run package` builds the Windows bundle. Use `pdm run package --dist-dir dist/review` while another bundle is running, then `pdm run smoke-package --executable dist/review/xenix/xenix.exe` to verify that output.
- `pdm run smoke-package --verify-offline-reuse` verifies the packaged executable and then repeats the vector query in a fresh process without access to the component archive.
- `pdm run build-edition <self-hosted|consumer|headless>` builds a candidate from a Git revision. See [Product Editions](docs/40-deployment/product-editions.md) for platform requirements, dependency isolation and output paths.
- `pdm run diagnostic-bundle` creates a local support archive (logs, task logs, install id, database summaries) without the raw database.
- `pdm run release-identity` verifies tag/version/promotion identity before pushing a release tag.
- `pdm run release-controls-audit` audits repository branch-protection and Environment rules.
- The benchmark has no automated tests of its own infrastructure. Verify changes with collection, static checks, saved-report inspection and explicitly selected live tasks or manual Judge calibration as needed.
- Every live benchmark summary prints a trace id and absolute JSON report path; inspect its lifecycle events and exception chain before rerunning a paid cell.
- `pdm run benchmark-agent-harness -- --collect-only -q` and the headed variant collect the same four default representative business tasks without provider calls. Use a concrete `tests/e2e/agent_harness/test_*.py[::test_name]` selector to run a task explicitly; selecting a file also includes its contrast nodes, and the whole directory includes historical cases. `--business-variant confirmation` changes representative tasks; named contrasts keep their own input. Scenarios do not add business-family weight. See the benchmark guide for contrast selectors.
- Run the affected service tests before a paid Agent benchmark; use the complete portfolio when impact warrants it. The commands remain independently executable: benchmark code never imports service tests or reads their reports. Omit `--model` to use the one configured default model, or supply exactly one override. The manual workflow requires both selectors but passes only job success—not test data or reports—across the service-to-Agent ordering edge.
- `pdm run benchmark-agent-harness -- --llm-settings <path> --embedding-settings <path> --judge-llm-settings <path> --judge-model <provider/model>` runs the default portfolio. The campaign task needs configured Knowledge embeddings; all four tasks request Judge evaluation. A task may contain two user requests, sharing one runtime and thread. Sampling and retries follow production behavior without benchmark round/token quotas; the external process deadline still applies to the task, and invocation token cost gates subsequent tasks. Reports preserve both deliveries and per-request usage.
- `pdm run benchmark-agent-harness-calibrate-judge` optionally measures Judge agreement on labelled examples. `pdm run benchmark-agent-harness-evaluate characterize <reports...>` describes all supplied attempts for one task, mode and configuration, including failures; `compare --baseline <reports...> --candidate <reports...>` compares equally shaped cohorts. Policy v3 reports task verdicts, unscored attempts, resource coverage and total Subject tokens per success including failed attempts. `formal` retains the three-headless-plus-one-headed acceptance rule. Calibration and a clean working tree are not prerequisites; v5 and v6 remain separate cohorts. See [the benchmark guide](docs/30-unit-tdd/agent-harness-benchmark.md) for interpretation and limits.

Use the smallest verification set that proves the affected contract. Run `pdm run test` and `pdm run check` when the change has repository-wide or uncertain impact.

### Consumer desktop API

The [desktop OpenAPI exporter](backend/scripts/export-openapi.mjs) selects public operations from the backend Zod contracts. It excludes administrator commands, payment callbacks and test controls. Use Node 22.12+, the locked backend dependencies, Python 3.14.2 and `uvx`. Run these commands from the repository root.

```sh
node --experimental-strip-types backend/scripts/export-openapi.mjs
python scripts/generate_consumer_api.py
python scripts/generate_consumer_api.py --check
pdm run python scripts/check_consumer_api.py
```

The first command writes OpenAPI 3.1 to stdout. Generation reads it directly and updates the [Python client](src/xenix/consumer_api/) without adding a runtime Node dependency. Keep the generated inputs, models and operations with the contract change. The handwritten transport handles credentials, cancellation and streaming. The backend CI verifies that generation is current and replays the HTTP examples checked by the backend tests through the desktop bindings.

### Choosing a feedback loop

`pdm run feedback --list` shows the exact offline selectors. Each `pdm run feedback <route>` prepares the worktree and writes a fresh `result.json` under `.runtime/feedback/` or `--output <directory>`. It records failed test IDs and phases alongside `pytest.xml` when pytest produces a report. Every selected test body must run and pass locally. Empty, filtered, skipped and distributed runs fail. Windows CI and `verify` require every route to resolve and all its tests to pass during the full run. Use the full portfolio for changes that span routes.

| Changed behavior | Focused route | Broader evidence when needed |
| --- | --- | --- |
| Background dispatch, recovery, cancellation | `pdm run feedback jobs` | Real desktop composition via isolated smoke |
| Data cleaning and registered outputs | `pdm run feedback cleaning` | Agent guidance and packaged worker imports |
| Conversation queue, Stop and callback delivery | `pdm run feedback turn` | `pdm run test tests/ui/test_chatbot_contract.py -q` |
| Provider failure, model switch and window reopen | `pdm run feedback conversation` | Review `ui/conversation/timeline.json` and the three adjacent widget trees and screenshots. Only the HTTP transport is simulated for the conversation. |
| UI Lab and evidence capture | `pdm run feedback lab` | Capture the affected scenarios and run Windows native smoke |
| Application assembly or dependency imports | `pdm run check`, then `pdm run smoke --isolated` | Bundle and packaged smoke after import-path changes |
| Documentation only | Inspect changed links, commands, and ownership consistency | Check any runtime claims that need new evidence |

### Fixtures and completion

`tests/conftest.py` provides opt-in `app_paths` and `storage` fixtures. `app_paths` resolves a fresh runtime home through production configuration; `storage` applies production migrations and disposes its engine even after a test failure. A test that needs no database requests only `app_paths`. Fixtures that start workers depend on `storage` and release those workers in their own teardown, before the engine closes. Avoid success-only disposal at the bottom of test functions.

Coordinate concurrency with events/barriers and use `JobScheduler.wait_idle(timeout)` when the assertion needs the completed scheduling outcome. Worker entry alone does not mean its terminal database write is visible. A timeout bounds a stuck test; it must not substitute for arranging the tested ordering. The runner reserves a new temporary root for every invocation, including repeated calls from the same process, and preserves explicit `--basetemp` arguments.


## Qt Widget Lab

Use the Widget Lab for the shortest deterministic feedback loop around an admitted Qt Widgets state:

- `pdm run ui-lab -- --list --json` discovers scenario IDs without starting Qt or any application service.
- `pdm run ui-lab -- chat.empty` opens the searchable gallery at one scenario.
- `pdm run ui-lab -- design.foundations` opens the [desktop design system](DESIGN.md) samples. `design.conversation` applies the same styles to the production conversation widgets using synthetic data.
- `pdm run ui-capture -- chat.mixed-timeline --output ui-artifacts/local` renders a fixed synthetic state and writes `manifest.json`, `tree.json`, and `actual.png`.
- `pdm run ui-capture-all --output ui-artifacts/scenarios` captures every admitted scenario and writes `verification.json` after checking the batch, manifests, widget trees and decoded image dimensions on disk. Recheck saved evidence with `pdm run ui-capture-all --verify <run-dir>`. `--prune-runs` removes only historical Xenix capture run directories under the output root.
- `--isolated` selects a unique fresh temp home for smoke and production runs; the real user home is never read, migrated, or written. Combine with `pdm run smoke` or `pdm run dev`.
- `main.history-populated` renders the production history panel (not the full application). `settings.provider-and-ocr` composes the production provider editor and OCR card with in-memory draft/status ports.
- `pdm run pytest --direct tests/ui -q` runs the offscreen widget contracts.
- `pdm run pytest --direct tests/ui_models -q` exercises the pure conversation state and injected execution boundary without constructing a widget.
- `pdm run ui-native-smoke` starts a separate `windows` QPA process for the small exposed/active/focus/dialog and custom-paint tripwire.
- `pdm run ui-artifacts-index` rebuilds the bounded agent-readable inventory for the allowlisted `ui-artifacts/` directory.

Scenarios live in `scripts/ui_lab/` and import production widgets without importing the application composition root. A new scenario must have a stable dotted ID, synthetic non-sensitive data, an explicit viewport/style/locale, a bounded readiness condition, and cleanup for every timer, worker, or window it owns. It must construct without a runtime home, database, network adapter, update check, OCR runtime, or ML worker. Reuse the same factory from interactive, capture, and test paths; do not create a second fixture language or assert pixel equality in ordinary widget contracts.

The capture driver applies the scenario's render identity (style, font, locale) before the scenario builds its widgets. Tests and the gallery follow the same order so that font metrics, translator, and style hints are always resolved before widget construction.

On Windows/offscreen the lab registers the installed Segoe UI faces into the current Qt process when necessary; it never installs or downloads fonts. A missing/mismatched text font rejects capture. Manifests record both the requested font and `QFontInfo`'s resolved font, so icon-font fallback cannot masquerade as a stable render environment. Keep screenshot baselines capture-only until this resolved identity is stable on CI.

When adapting a scenario to pytest-qt, let `qtbot` own widget deletion and use `before_close_func` for the scenario's cleanup. Do not also call the handle's `close()` (which schedules deletion) on a registered widget.

## Change-Specific Review

- UI changes follow the nearest local UI guidance. Cross-unit interaction or authority changes are reviewed against [Product TDD](docs/20-prd-tdd/README.md).
- Storage changes are reviewed against [Storage Ownership](docs/20-prd-tdd/storage-ownership.md); migrations also follow [Local State Evolution](docs/40-deployment/local-state-evolution.md).
- Runtime changes use the [Deployment index](docs/40-deployment/README.md); packaging changes follow [Packaging](docs/40-deployment/packaging.md) and the packaged smoke gate.
- New cross-unit ML states or result semantics update the [ML Task Lifecycle](docs/20-prd-tdd/ml-task-lifecycle.md); runtime locations remain Deployment or source truth.

## Testing Intent

- Avoid adding a narrow regression test for every fixed bug. A past failure is evidence to inspect the durable contract, not by itself a reason to preserve a tiny test forever.
- Prefer a small acceptance portfolio around irreplaceable business outcomes, irreversible data risks, migration/release compatibility, and a few critical cross-boundary workflows.
- Use typed boundary models, mature library guarantees, static analysis, packaged smoke, and clear ownership before adding lower-level behavioral cases.
- Do not add tests that restate source definitions, type/schema constraints, enum membership, library behavior, defensive branches, widget structure, or incidental implementation details.
