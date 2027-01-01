# Application Composition

This document owns local assembly, cleanup, desktop rendering seams, and application error-reporting guidance. Domain authority remains in [Product TDD](../20-prd-tdd/README.md); startup recovery and runtime homes remain in [Deployment](../40-deployment/README.md).

```mermaid
flowchart TD
    App[app.py: startup and recovery] --> Lifetime[ApplicationLifetime]
    App --> Composition[application_composition.py: desktop wiring]
    Composition --> Runtime[runtime_composition.py: shared services]
    HTTP[headless.py: HTTP routes] --> Runtime
    Composition --> UI[MainWindow and feature factories]
    Runtime --> Workspace[Workspace]
    Workspace --> Ports[Feature-specific service ports]
    HTTP --> Workspace
    Runtime --> Agent[build_headless_agent_services]
    Runtime --> Knowledge[Knowledge import / derivation / index]
    Agent --> Scheduler[JobScheduler]
    Knowledge --> Scheduler
    UI --> Ports
```

`app.py` creates QApplication, translations, splash, logging/observability, and storage, then delegates service and window wiring. Heavy imports stay on the application thread, with progress/event processing between prewarm boundaries. Prewarming returns no dynamic service namespace; actual dependencies are ordinary imports in the composition root. The desktop rendering seams below explain the Qt Quick splash constraints.

[`build_headless_agent_services`](../../src/xenix/services/agent/composition.py) 创建工作区共用的领域服务、会话和调度器。[工具注册](../../src/xenix/services/agent/tools.py) 通过 `ToolServices` 取得同一组实例。领域服务由带类型的工厂延迟创建，代理仅转发普通方法和属性访问，不能依赖特殊方法或 `isinstance` 判断。具体实现由装配层绑定，领域模块无需导入应用入口。

## 从接口阅读工作台

从 [`Workspace`](../../src/xenix/application_services.py) 看一个项目内可执行的操作。桌面入口把每个窗口用到的接口交给它，无界面入口在应用生命周期内复用同一工作区。两条路径都通过 [`build_runtime_services`](../../src/xenix/runtime_composition.py) 装配。

- [对话](../../src/xenix/services/agent/contracts.py) 的流式提交先报告附件准备进度，再用快照确认追加。停止后仍接收最终快照。标题更新可晚于提交结束，不能用来判断下一轮是否可提交。
- [消息提交](../../src/xenix/services/llm/conversation.py) 在准备附件前用 `claim_user_submission` 认领会话。`append_user_message` 同时登记新消息和附件，重复提交只返回快照，重复释放认领也不会影响下一次提交。
- [数据](../../src/xenix/services/dataset_contracts.py) 区分登记新文件和引用已有数据。桌面与 HTTP 都用 `dataset_attachment` 从托管副本取得附件信息，原文件可用性只影响打开来源。
- [列选择](../../src/xenix/services/tabular_schema.py) 由 `TabularSchema.resolve_indexes` 按数据表头解析。训练任务创建时把选择固定为 [`ColumnRoleBinding`](../../src/xenix/services/ml/column_roles.py)，执行器和已发布模型按角色取列，列的物理顺序不代表业务含义。
- [训练和评估](../../src/xenix/services/ml/contracts.py) 通过 `TrainingTaskRequest` 共享训练与调参的数据快照和后续计划。[MLService](../../src/xenix/services/ml_service/service.py) 在模型发布后衔接评估，`EvaluateTaskRequest.from_training` 沿用快照，文本处理读取已训练的模型资源，不再依赖临时词典。
- [工具结果](../../src/xenix/services/agent/tool_results.py) 定义对话可见的数据回执、查询表、模型目录、训练结果和任务状态。工具调用方根据回执中的引用访问成果。
- [成果查询](../../src/xenix/services/audit_contracts.py) 先确定范围，再用 `OutputFilter` 缩小结果。`ThreadScope` 包含本会话生成和明确引用的成果，`ProjectScope` 按生成会话当前所属项目归集。
- [任务中心](../../src/xenix/services/job_scheduler.py) 通过 `JobActions` 发起操作，从 `JobQueryService` 读取状态。[知识库队列](../../src/xenix/services/knowledge_workspace_service.py) 通过 `KnowledgeTaskActions` 把重试送给实际失败的阶段，合并显示的导入记录仍使用原导入编号。

自部署版从同一份 AI 设置解析对话和向量模型，向量会话在操作期间固定连接和模型配置。消费版通过 `ManagedRuntime` 一次提供账户模型、向量设置、本地计算和自动 OCR 服务。

桌面创建窗口、HTTP 绑定工作区后，各自调用 `RuntimeServices.start()`。此时 ML 和知识库处理器均已注册，调度器才能恢复和分发任务。启动后禁止新增或替换处理器，路由和并发约束见[后台任务契约](../20-prd-tdd/job-feed-contract.md)。

## 跨模块的提交顺序

- [对话循环](../../src/xenix/services/agent/sampling_loop.py) 驱动采样并决定何时结算或撤销。[会话服务](../../src/xenix/services/llm/conversation.py) 把完整的待提交结果交给调用方，交付前关闭流会取消占位。[采样记录](../../src/xenix/services/llm/sampling_exchanges.py) 将整轮工具调用和结果一起写入历史。[界面事件投影](../../src/xenix/services/agent/chat_projection.py) 可展示尚未提交的进度，恢复时以已提交快照为准。
- [数据集登记](../../src/xenix/services/dataset_registration.py) 在调用方的事务中写入表及其来源。新消息与附件登记一起提交，重复提交直接返回原快照。[模型任务提交](../../src/xenix/services/ml_service/submission.py) 先保存评估与已发布模型的关联，再允许调度器执行评估。
- [知识导入](../../src/xenix/services/knowledge_import_service/pipeline.py) 校验工作进程的回执，提交完整的文档代际后才通知派生阶段。[知识包格式](../../src/xenix/services/knowledge_bundle_format.py) 统一校验清单和内容绑定。[存储清理](../../src/xenix/services/knowledge_import_storage_maintenance.py) 还须确认目录归属及引用关系，无法确认归属时保留文件。

## 资源与宿主

Register each acquired resource with `ApplicationLifetime` immediately. Release order is the window and its feature work, scheduler, Knowledge services, database engine, observability flush, then logging. Startup failure uses this same owner; repeated window/application close releases resources once, and a cleanup exception is logged without preventing later cleanup. Scheduler shutdown stops admission and has a bounded worker wait; a warning reports workers still running after that deadline, rather than claiming every domain has drained.

`ApplicationServices` 供宿主诊断和有界面基准测试观察当前实例。窗口的依赖由装配层和功能工厂提供。

MainWindow owns navigation, grouped project history, and the scope of the in-window inspector. ChatWorkspace keeps unsent input with its conversation or its new-analysis project during a window session. It binds the draft to a durable conversation on first submission. Registered dataset selections enter the existing turn input as dataset IDs. A submitted input belongs to its original turn and can be recovered in that conversation's queue if preparation fails after the user leaves it.

ChatWorkspace decides each settled turn's sidebar marks because only it knows whether that conversation is on screen; HistoryPanel renders them from `HistoryThreadSummary` and writes them through `HistoryPort`.

## Desktop Rendering Seams

The bootstrap path performs process-global Python and C-extension imports on the application thread because importing them concurrently with PySide has caused native aborts. Keep the splash as a top-level `QQuickView` and keep its continuous motion in Qt Quick `Animator` types so the scene-graph render thread can present frames while the application thread is blocked. Do not replace it with a `QWidget` timer, a regular QML animation, or `QQuickWidget`; those all depend on the application thread. Stage text may continue to update at bootstrap boundaries.

[Qt 样式入口](../../src/xenix/ui/design.py) 在创建控件前为应用配置 Fusion、调色板和字体。新窗体在根控件应用主题，控件按角色选择共享样式。样式只作用于指定的控件或子树，页面仍负责信号、可访问标识和业务状态。输入法、选区、粘贴和快捷键沿用 Qt 控件行为。

确认、提示、进度和单行输入使用[应用内弹窗](../../src/xenix/ui/dialogs.py)。调用方提供文案和操作是否有破坏性，并处理返回结果。标准按钮和窗口动作跟随当前应用语言。组合示例见[工作器配置向导](../../src/xenix/ui/ssh_worker_setup_wizard.py)。

On Windows, QApplication receives the design-system font family list before any windows are created. The application-level list keeps Microsoft YaHei UI available to the composer and rich-text documents, where Qt stylesheet inheritance can otherwise fall back to mixed CJK families. Verify the resolved glyph runs in the native window smoke.

Windows 任务栏图标按系统配色切换。应用固定使用浅色主题，所以在 Qt 通知主题变化时重新读取系统配色。Qt 用同一个应用图标生成标题栏小图标和任务栏大图标，按逻辑尺寸区分两者，避免高分屏上标题栏图标变白。

The user-message bubble uses separate custom painting in `UserMessageCard` and `UserMessageBody`. The card paints the design-system fill and radius, and the body draws the transparent text document. Keep both Qt widget backgrounds transparent since a `QFrame.StyledPanel`, `QTextBrowser`, or `QAbstractScrollArea` background stack can cover the card or text during Windows repaints. Verify the fill and text through the native resize smoke after changing this path.

用户与助手的内嵌图片共用 `ArtifactPreviewDocument`；SVG 预览使用锁定图表依赖的 `svg_to_png` 文字引擎，避免 Qt SVG 对通用字体和样式的不同解析把图例挤出画布，原始文件保持不变。
每个文档按当前屏幕密度缓存一份最大逻辑预览尺寸的源位图；窗口宽度改变时从源位图缩放，屏幕密度改变时重新生成源位图，避免拖动窗口反复转换 SVG 或累积缩小后的清晰度损失。
`QTextDocument` 按 URL 缓存图片资源，仅改变文本宽度不会重新加载图片；尺寸或密度变化后必须更新当前文档的图片资源并触发布局，保留文档内容和选择状态。

Splash resource collection belongs to [Packaging](../40-deployment/packaging.md).

## Error Reporting

Runtime exception logging is shared by desktop and headless callers. The desktop installs its Qt presentation adapter after creating QApplication. Internal exceptions must remain observable without turning a failed GUI operation into an application exit. Retain the original traceback and distinguish failed reads from successful empty results; do not manufacture zero counts, successful states, or unexplained defaults after an internal failure.

`xenix.exceptions.report_exception` logs the traceback. The desktop adapter owns queuing, deduplication, and presentation on the GUI thread. Background workers carry their failure back to the UI or report it through this entry point; they never construct Qt dialogs themselves. The presenter serializes dialogs and coalesces identical reports while they are pending or visible. The application installs its Python and threading exception hooks after creating QApplication; a splash must not obscure an error dialog. Headless processes retain diagnostics in logs.

A GUI boundary settles the failed operation and stops its failed automatic polling before reporting, so the user can dismiss the error and retry. Stale background results may be excluded from the current view, but their failures still need logging. Optional enrichment may preserve the main view after reporting an internal failure; that continuation must not erase the failure.

Expected validation, cancellation, and unavailable optional resources retain their explicit domain feedback. Canonical Tool and task failures remain in their existing result surfaces with diagnostic logging. A failure after successful domain work does not undo that work merely because notification or presentation failed. Capture diagnostics before clearing exception frames that retain native resources.

## Verification

Existing verification includes `tests/ui/test_exception_dialog.py` and the background-loading routes in `tests/ui/test_knowledge_background_loading.py`; source owns exact signatures and callback mechanics.

`tests/runtime/test_application_lifetime.py`, `tests/runtime/test_lazy_services.py`, and the scheduler/Knowledge integration routes in the Job contract verify the local invariants. [Desktop composition acceptance](../../tests/runtime/test_application_composition.py) starts the actual desktop graph in a separate Qt process. It follows a local text file through scheduled import, derivation, index building, and retrieval, then checks that the completed work appears in the inspector’s Background tasks tab. `pdm run smoke --isolated` exercises the broader desktop integration. After changing import paths, run the packaged gate to cover frozen discovery and worker imports.

后台任务与知识库队列共用 [`AsyncRead`](../../src/xenix/ui/async_read.py)。切换查询用 `submit` 丢弃旧结果，轮询用 `refresh` 合并等待中的刷新并保留本次结果。隐藏时调用 `invalidate`，关闭底层服务前调用 `shutdown` 等待读取结束。

成果目录和详情使用 AuditQueryService。后台任务页使用 JobQueryService 查询任务，并复用 AuditQueryService 判断任务成果是否可用，两页通过任务及来源会话标识相互定位。数据栏通过 DatasetService 读取已登记数据的有界预览。ChatWorkspace 发出会话变化，主窗口据此切换检查栏的项目与会话上下文。新建分析按需从附件菜单打开数据选择，侧栏提供应用级后台任务入口。
