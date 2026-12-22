# 三版本交付与运营体系

目标是让 Headless、消费版和自部署版由同一条源码主线分别构建。用户已批准直接实施和自由提交，并指定消费后端在 `website/` 同级使用 TypeScript、Hono、Drizzle ORM、Zod、PostgreSQL、pnpm 和 Vite。当前不涉及正式发布。

UI 已合入本地 `develop`，当前工作树在该基线上推进。前一轮共用运行时改造及 403 项离线回归保留为工程基线。

## 实现与验证

[三种形态的交付与运营方案](delivery-design.md) 保留工程设计和发布后续。实际运行和构建方式由 [部署文档](../../docs/40-deployment/product-editions.md) 与 [消费服务文档](../../backend/README.md) 持有。

- 三个构建目标由 `release.toml` 定义，命令从指定 Git 修订版构建并记录制品身份。Windows 继续采用 PyInstaller 与 Velopack。Headless 为单工作区 Linux 容器。
- 已在真 PostgreSQL 验证迁移、注册、登录、赠送积分、并发扣减、失败返还和流式工具调用。已在真实 Qt 消费版窗口注册并看到 20 初始积分。消费版模型适配器走已构建的 Hono 镜像取得模拟模型回复并实扣 1 积分。
- 原生快速回归 326 项通过。官网静态构建、Worker dry run、本地 D1 迁移和按版本下载验证通过。
- 两个 Windows 安装包均已生成，封装后的启动与知识库冒烟通过，并核对了各自的程序、安装 ID 和更新渠道。自部署版制品记录 `3431e42`，消费版记录 `d023834`。
- Headless Linux 镜像和可重新导入 Docker 的压缩归档已生成，记录 `d9fa481`。实测鉴权、项目、CSV 导入、提交会话和保存模型回复。替换容器后从同一卷读回了原有会话。镜像中未安装 Qt 与 Velopack。
- 三个本地制品对应的提交包含相同的 `src/xenix`，其间的改动属于打包、官网和文档。每件制品的 `build.json` 保留准确的 Git 身份。

## 已有设施与可用证据

- Native CI 运行回归、原生冒烟和界面取证。现有 Windows 发布经受保护的标签构建和验证，OSS 的 Velopack 更新源决定已发布版本。
- 现有官网在 `website/`，使用 Pages、Worker 与 D1。现有单个下载地址由 Worker 配置。本轮补齐本地页面、Worker 和 D1 联调，新增无云凭据的下载冒烟并接入 Website CI。
- 正式模型服务、Stripe 商户与价格、Webhook、下载地址和更新源由部署环境配置。当前记录的是本地候选制品和测试数据库中的行为。

官网构建、Worker dry-run 和下载冒烟的本地验证已完成。从两进程开发入口实测同源 HTTP 页面、健康检查和下载。空白本地 D1 自动迁移，冒烟重开数据库后仍只有一条测试记录。 [官网文档](../../website/README.md#checks)
