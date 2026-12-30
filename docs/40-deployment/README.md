# Deployment Operations

消费版变更及上线决策可查看[商业上线清单与实测缺口](consumer-readiness.md)。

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
