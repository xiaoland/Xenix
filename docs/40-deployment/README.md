# Deployment Operations

消费版按操作查阅，避免把历史实测当作本次发布结果。

- [发布触发与版本管理](../../CONTRIBUTING.md)，[客户端构建目标与更新渠道](product-editions.md#预演自动更新)
- [部署与恢复，按变更选择入口](../../infra/consumer/README.md#按变更选择入口)，[核对实际在服版本](../../infra/consumer/README.md#核对实际在服版本)
- [查单、补发与退款](../../infra/consumer/jinshuju/README.md)，[分析视图与账务核对](../../analytics/README.md)
- [商业上线清单与实测缺口](consumer-readiness.md)

Use this layer when runtime or release operations fail, or when an action can destroy local state. Route by trigger:

- Build, packaged acceptance, distribution, packaged-only failure, or rollback: [Packaging](packaging.md)
- Candidate builds, Headless service startup, or consumer API deployment: [Product Editions](product-editions.md)
- Reconcile local tooling, caches, and workspace artifacts: [Development closeout](development-closeout.md)
- 在 Mac 上开发、分别制作 Apple 芯片与 Intel 安装镜像及验证安装包：[macOS 桌面版](macos-distribution.md)
- Build/publish an unsigned Velopack Setup or operate the Alibaba OSS feed: [Windows Distribution](windows-distribution.md)
- Locate active state, inspect evidence, back up, reset, restore, or create a support bundle: [Runtime State](runtime-state.md)
- Configure or diagnose logs, traces, metrics, or OTLP export: [Observability](observability.md)
- Understand automatic migration, unsupported state, or migration failure recovery: [Local State Evolution](local-state-evolution.md)

Source, configuration, scripts, and tests own exact paths, archive manifests, schema versions, fields, and automation behavior. These runbooks retain operator decisions, failure boundaries, and verification evidence.
