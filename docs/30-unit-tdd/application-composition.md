# Application Composition

This document owns local assembly, cleanup, desktop rendering seams, and application error-reporting guidance. Domain authority remains in [Product TDD](../20-prd-tdd/README.md); startup recovery and runtime homes remain in [Deployment](../40-deployment/README.md).

```mermaid
flowchart TD
    App[app.py: startup and recovery] --> Lifetime[ApplicationLifetime]
    App --> Composition[application_composition.py: desktop wiring]
    Composition --> Runtime[runtime_composition.py: shared services]
    Composition --> UI[MainWindow and feature factories]
    Runtime --> Agent[build_headless_agent_services]
    Runtime --> Knowledge[Knowledge import / derivation / index]
    Agent --> Scheduler[JobScheduler]
    Knowledge --> Scheduler
    UI --> Ports[Feature-specific service ports]
```

`app.py` creates QApplication, translations, splash, logging/observability, and storage, then delegates service and window wiring. Heavy imports stay on the application thread, with progress/event processing between prewarm boundaries. Prewarming returns no dynamic service namespace; actual dependencies are ordinary imports in the composition root. The desktop rendering seams below explain the Qt Quick splash constraints.

The headless Agent factory constructs the common graph. Its typed lazy factories delay domain implementations without string-based module/class lookup. A lazy service forwards ordinary method/property access and is unsuitable for Python special methods or `isinstance` checks. Register implementations in composition; do not add imports from a domain back into the application.

Desktop assembly shares one AI settings source across the provider editor, conversation, and Knowledge text vectors. The settings service resolves model choices against the provider registry and projects request settings to the chat and embedding adapters. Each adapter owns its wire protocol, and a Knowledge embedding session freezes the resolved connection and profile for the operation.

Shared runtime assembly registers the ML and Knowledge handlers against one stopped scheduler. The desktop starts recovery and dispatch after building the window. A caller of the shared runtime starts the scheduler after wiring its entry point. No handler may be replaced or added after start; this makes the full recovery graph and routing table stable for the process lifetime. See [Job Feed Contract](../20-prd-tdd/job-feed-contract.md) for kind routing and domain concurrency.

Register each acquired resource with `ApplicationLifetime` immediately. Release order is the window and its feature work, scheduler, Knowledge services, database engine, observability flush, then logging. Startup failure uses this same owner; repeated window/application close releases resources once, and a cleanup exception is logged without preventing later cleanup. Scheduler shutdown stops admission and has a bounded worker wait; a warning reports workers still running after that deadline, rather than claiming every domain has drained.

`ApplicationServices` projects the Agent and Knowledge handles for host diagnostics and headed benchmarks. It is not a widget dependency bag. Window factories close over the exact service ports each feature needs; `MainWindow` continues to own shell navigation rather than feature-service construction.

MainWindow owns navigation, grouped project history, and the scope of the in-window inspector. ChatWorkspace keeps unsent input with its conversation or its new-analysis project during a window session. It binds the draft to a durable conversation on first submission. Registered dataset selections enter the existing turn input as dataset IDs. A submitted input belongs to its original turn and can be recovered in that conversation's queue if preparation fails after the user leaves it.

## Desktop Rendering Seams

The bootstrap path performs process-global Python and C-extension imports on the application thread because importing them concurrently with PySide has caused native aborts. Keep the splash as a top-level `QQuickView` and keep its continuous motion in Qt Quick `Animator` types so the scene-graph render thread can present frames while the application thread is blocked. Do not replace it with a `QWidget` timer, a regular QML animation, or `QQuickWidget`; those all depend on the application thread. Stage text may continue to update at bootstrap boundaries.

On Windows, QApplication receives the design-system font family list before any windows are created. The application-level list keeps Microsoft YaHei UI available to the composer and rich-text documents, where Qt stylesheet inheritance can otherwise fall back to mixed CJK families. Verify the resolved glyph runs in the native window smoke.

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

成果目录和详情使用 AuditQueryService。后台任务页使用 JobQueryService 查询任务，并复用 AuditQueryService 判断任务成果是否可用，两页通过任务及来源会话标识相互定位。数据栏通过 DatasetService 读取已登记数据的有界预览。ChatWorkspace 发出会话变化，主窗口据此切换检查栏的项目与会话上下文。新建分析按需从附件菜单打开数据选择，侧栏提供应用级后台任务入口。
