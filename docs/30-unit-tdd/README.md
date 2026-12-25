# Unit Design

Local design routes: [Application composition, cleanup, and error reporting](application-composition.md), [Persistent object identity](persistent-identity.md), [Data cleaning](data-cleaning.md), [Agent Tool boundaries](agent-tools.md), [Text classification](text-classification.md), and [Agent benchmark](agent-harness-benchmark.md). The remainder of this page owns LLM Conversation / Agent Harness seams.

## Admission

The [LLM conversation boundary](../20-prd-tdd/llm-conversation-boundary.md) is the sole cross-unit authority for topology, ownership, and primary sequences. This document records only local seams that are expensive to reconstruct while changing the LLM Conversation / Harness implementation; it does not restate or supersede that contract.

Exact records, event shapes, Tool schemas, fields, registries, and method signatures remain source and test truth. UI rendering contracts remain in typed Chatbot events, UI code, and integration tests.

## Agent Harness 的设计原则

**减少模型必须做出的决定，与限制模型能够表达的东西，是两件不同的事。**

设计工具、上下文和回答界面时，先区分哪些决定取决于用户目标，哪些细节每次都能由系统可靠地处理。
让系统承担后者，给前者保留组合和改写的空间。例如，绘图服务可以绑定已选数据集并提供默认样式，Agent 仍能根据问题决定比较哪些指标、如何分组和排列视图。
涉及业务含义的选择要保留依据。退款按发生月还是订单月归属会改变净回款，应优先采用用户已给出的规则，确实缺失且影响结论时再询问。

遇到模型反复出错，先看它当时拿到了什么信息、必须做哪些选择、能否从执行反馈中发现偏差。用同一任务和一个改变业务条件的变体复验，既看常见请求能否更容易答对，也看原来能表达的合理解法是否仍然可用。
数据访问权限、执行安全和结果归属由各自的服务边界强制执行，不能依赖模型自行遵守。

## 完整回答中的交互

支持交互的新会话保存版本化的[回答约定](../../src/xenix/services/answer_ui.py)。关闭后，发送给模型的系统消息移除交互指令，重新开启后继续使用原版本。后续轮次只发送历史助手回答的可读正文，不重复发送 JSX。模型先给可单独阅读的结论，再按需要用 JSX 表达局部状态和联动。原始消息仍由 Conversation 保存。只有带该约定的助手回答可以投影出交互内容，复制、普通阅读和业务评估只取正文，界面不解释用户消息、工具结果或历史代码示例。

[会话投影](../../src/xenix/services/agent/chat_projection.py)在启动交互时只为本轮附件中的小表提供按数据集 ID 解析的只读副本，不接受文件路径、跨轮引用或截断预览。引用无效时保留文字。受支持的是最多 25 行且序列化不超过 32 KiB 的完整表，试算不会创建或代替正式成果。

[工作进程](../../scripts/answer_ui/worker.cjs)将 JSX 编译成 JavaScript，只在 QuickJS 的 Wasm 实例中运行生成的程序。Windows Job 限制单进程和内存，分配失败时不发送源码。Node 负责转译并仅获准读取运行目录。生成程序的网络隔离依靠 QuickJS 没有宿主网络接口，Windows Job 本身不限制网络。宿主向实例提供局部状态、数据和组件构造函数。程序没有文件、网络、Qt、工具或发送消息的接口。[桌面接收边界](../../src/xenix/ui/conversation/answer_runtime.py)校验版本、展示树和数据范围，超时或失败时只撤下当前交互。

[原生面板](../../src/xenix/ui/conversation/answer_panel.py)按语义组合内容。[数值和表格](../../src/xenix/ui/conversation/answer_widgets.py)接收原始数值、单位和基准。宿主从同一对值计算差额，按列计算指定的合计，并处理数值对齐、数据条和窄窗口滚动。编号等字符串按原样显示。用户可以切换情景、展开依据、选中明细、调整步进滑块或填写自定义口径。趋势折线与阶梯线的含义由生成程序选择，桌面不推断哪种业务方案最优。

版本 1.1 接受唯一完整的专用代码块后附带普通说明，合并前后正文用于阅读与复制。普通代码围栏和成果链接均保留。多段、无效、未闭合或没有正文的专用代码块不运行，旧版约定继续要求代码块位于回答末尾。缺少正文时可起草要求补充文字的追问。自定义追问输入只留在原生控件，点击带入时和当前条件一起追加至输入框，工作进程无法读取。

[服务流](../../src/xenix/services/llm/service.py)在一次尝试中识别到完整的交互起始行时，允许提前发送一次进度事件。原生进度条遵循系统动效设置，重试、取消或最终快照会移除占位。半成品源码、正文和链接不进入进度事件，只有成功提交的回答可交互。

[时间线](../../src/xenix/ui/conversation/timeline.py)只为刚提交的最终回答自动启动交互。同一消息与相同源码、数据的完整刷新复用已有面板。每条时间线只允许一个活跃实例。切换会话或关闭窗口释放实例，重开后需手动启动。带入追问只追加可编辑文字，用户确认发送的内容才进入下一轮。

## Local Seams

- **UI feature ownership:** `MainWindow` owns shell layout and top-level navigation; `ChatWorkspace` owns conversation coordination and `ThreadDetailView` owns rendering. The shell does not own Settings, Knowledge, Jobs, or Audit Center service composition. The auxiliary-window coordinator receives feature factories from the application and shuts update/dialog work down before application services. History receives summaries and action ports; opening a thread remains a shell command. Provider editing owns an in-memory draft, while SettingsDialog owns persistence; OCR owns its own generation and shutdown. Runtime/benchmark observers obtain application service handles from the composition callback, never through widget storage or service fields.
- **UI turn presentation:** A pure UI-local controller gates callbacks by the active submission generation, tracks append acknowledgement, and admits the final snapshot after Stop. ChatWorkspace keeps that controller and each conversation's message queue in memory. Switching threads changes the visible controller while background submissions continue. Before append, a failure preserves the corresponding draft in the composer or queue. After append, it reloads canonical history.
- **UI operation feedback:** Expected failures from link activation, attachment preparation, model selection, or other non-Harness UI commands use an auto-dismissing non-modal notification. A terminal Harness submission failure uses the same notification surface until dismissal, the next submission, or Thread selection; connection retries and Tool failures remain visible in the conversation UI. Internal exceptions follow [application error reporting](application-composition.md#error-reporting).
- **Submission:** Harness validates UI input and stages files through DatasetService. `LLMConversationService` accepts the prepared batch through `PreparedAttachments` so the User Message and the registrations share a commit. Dataset blocks are canonical context; source attachments are presentation-only data derived later from Dataset provenance.
- **Agent instructions:** The default system prompt owns general behavior, interface language and delivery/link conventions; Skill bodies own domain judgment; Tool descriptions own inputs, effects and returned values. Put each rule where the caller needs it, without duplicating capability catalogs or prescribing a universal sequence. A Thread retains its saved system prompt and original ToolResults; changing defaults does not rewrite history or require a migration.
- **Tool descriptions:** Names, types, enums and schema defaults carry self-evident parameter information. Descriptions supply what those cannot express: units and index coordinates, source identity, cross-field meaning, execution effects and runtime defaults such as automatic chart styling. References hold longer examples. Simplification should remove repetition while preserving these distinctions; deleting every description is an ablation, not the production policy.
- **SQL sources:** Query and transform use one explicit alias-to-Dataset mapping for both single-source and multi-source SQL. This removes the hidden default table name and competing input forms; the data Tool resolves the mapping into the SQL service's existing bindings. Derived Dataset lineage retains every source and alias, while the required pre-execution Agent explanation remains separate from executable parameters.
- **Skill discovery:** Each request lists loaded Skill names and concise descriptions of unread Skills. `agent.skill.activate` reads guidance and one resource index without activating business Tools; maintenance metadata stays in the local catalog. References and templates are readable by Skill name and path without first reading guidance. Resource readers do not query Conversation history; successful guidance reads only affect the context projection.
- **Tool discovery:** A separate system-message directory is derived from registered Tool names and descriptions, without a Skill-to-Tool mapping. `agent.tools.activate` accepts a batch mixing exact names and namespaces; each selector includes the same-named Tool and all dot-separated descendants, so `data.clean` includes both `data.clean` and `data.clean.metadata`, while `data` includes all `data.*` Tools. Overlapping selections are deduplicated and the result lists the expanded Tool names. Definitions appear on subsequent requests without loading Skill content. Knowledge lookup, Skill readers, Tool activation and result paging are available from the start; business Tools remain on demand. Successful activation calls determine visibility across history reloads, with their selectors expanded against the current registry independently of Skill reads. Old Skill activation records still identify loaded guidance but do not activate Tools. The LLM registry remains the schema and execution authority; no additional persistence or dispatcher is introduced.
- **Chart grammar:** The graph Tool accepts a Vega-Lite JSON object rather than maintaining a partial copy of the external grammar. The Tool owns argument shape and graph-mode selection; the graph service owns Dataset injection, field resolution and rendering. The selected Dataset is bound as the named source `data`, inherited by views without a source declaration; explicit references to that same name are supported. Conflicting inline or named sources produce a source error before field checks, rather than being silently deleted or replaced. Source checks visit view and lookup nodes, leaving literal data and user metadata intact. Xenix's own word-cloud configuration remains typed. Tool descriptions document the data boundary, while references hold chart examples.
- **Sampling and Stop:** Harness owns the live loop and converts LLM Conversation live notifications into Thinking/activity/connection Events. User-facing Stop routes a `thread_id` pause command to `LLMConversationService`; Harness does not own its pause state. The pending-Message cancellation map tracks callbacks until finalization, abandonment, or cleanup.
- **Pending completion:** LLMConversationService keeps private pending-exchange staging and performs Tool invocation/finalization. A Tool's direct returned value is the canonical ToolResult value: tabular Tools return XTT before the boundary receives it, and a typed ToolFailure remains that same value. Production Tool input is admitted through the Tool's strict Pydantic model; its provider schema is derived through the LLM-owned portable projector and is not a second schema authority. Harness must consume the resulting snapshot and decide only whether the new final frontier needs the next sample.
- **Context compaction:** [LLMConversationService](../../src/xenix/services/llm/conversation.py) owns compaction because it alone builds provider history; [compaction.py](../../src/xenix/services/llm/compaction.py) holds the budget, cut rules and summary prompt, and canonical Messages are never rewritten. Model windows are not configured, so an estimated request above 90,000 tokens (a 128k window) is compacted before sampling, keeping about 24,000 recent tokens; a provider context-length rejection compacts harder and retries that request once. A cut falls only before a user message or a whole model exchange, and the latest user message stays verbatim. The summary call uses the turn's model, provider path, stop handling and billing, and is journaled as usage operation `compaction`. Summaries live in `conversation_compaction` and stay byte-stable until the next one so providers can cache the prefix; dataset references from summarised messages are listed from canonical blocks, not left to the model. Editing history past a record's anchors removes it.
- **Tool identity and recovery:** Provider responses retain wire names even when their definitions were not advertised. Conversation stages exact alias resolution against the whole Registry, preserving the original name for provider replay; the Registry invokes by canonical identity and validates typed arguments. Schema activation only controls subsequent request context. Unknown names and argument decoding failures reach the ordinary failed ToolResult boundary, so their calls and usage remain observable and the Agent can repair them. InvalidToolArguments carries the received text and its ToolFailure until invocation; persistence stores the text in ToolCall content with a null decoded payload, and both provider replay and Tool details read that text. Streaming accumulates wire arguments and shares the complete-response parser. Invalid response envelopes and missing call identities remain Provider errors.
- **Worker error feedback:** Preprocessing worker failures retain the original error message for Tool feedback and the child traceback as an exception note for logs and diagnostic presentation. Internal Python frames must not be concatenated into the message sent back to the Agent; domain error details and repair hints remain available.
- **Model feedback:** Training and tuning Tools associate each retained candidate with its parameters, evaluation/baseline metrics, split and training scope, domain evidence and public model/report links. The Agent-facing projection merges repeated FIT/EVALUATE facts, omits absent model domains and mechanical storage identities, and preserves metric values, labels and limitations. Persisted ML results remain complete. Task queries return result summaries and related evaluations by default; explicit diagnostic details and logs remain available without making another query a prerequisite for delivery.
- **Projection:** First run the pure structural snapshot projection. Then, and only then, enrich Dataset blocks through DatasetService's read-only source presentation resolver and enrich Tool events with persisted Dataset derivation evidence resolved by ToolCall identity. Derivation projection must not inspect ToolResult content. A failed source resolver may omit the enrichment while preserving the Thread view, but its internal exception is reported through the application error boundary. The Chatbot renderer determines displayability: reasoning-only Assistant events allocate no Bubble. The derived source-attachment presentation is neither a canonical block nor provider context; its originating DatasetBlock remains both.
- **Deletion and usage:** Route deletion through the LLM Conversation service so its writer gate and repository dependency order remain intact. Project usage only from LLM Conversation's observability-derived overview after the matching terminal Assistant event.

## Current Non-assumptions

There is no durable completion-guard, step-budget pause/resume, Turn, Run, or cross-process pause recovery. The implemented runtime-only Thread pause blocks later provider admission, not Tool cancellation. Once an admitted Tool exchange has begun, it may converge its complete atomic result set; Harness then stops at that ToolResult frontier. After it, only a new explicit UserMessage clears pause; no stale-frontier replay occurs. Do not use legacy configuration or UI remnants as a lifecycle contract.

## Change Guidance

Preserve the public command/snapshot seam. A new provider, Tool, stream path, pause path, or source presentation must still converge on the canonical snapshot specified by Product TDD. It must not make Chatbot UI infer protocol state from storage or derive a second ToolResult from a raw Tool payload.

Read the nearest `src/xenix/services/agent/AGENTS.md` before changing this loop. Source and tests decide exact method/field behavior; this document only guards local ownership and sequence traps.

## Verification

- Harness coordination and direct ToolResult/XTT continuity: `tests/agent/test_agent_harness_first_slice.py`.
- Independent Skill reading and Tool activation: `tests/agent/test_agent_harness_first_slice.py`.
- ToolResult paging: `tests/llm/test_tool_result_pagination.py`.
- Conversation shell, callback gating, and Audit/Job Center presentation: `tests/ui/test_main_window_conversation.py`, `tests/ui/test_auxiliary_windows.py`, `tests/ui/test_chatbot_contract.py`, and `tests/ui_models/`.
- Knowledge retrieval and the lookup Tool: `tests/knowledge/test_knowledge_retrieval.py` and `tests/knowledge/test_knowledge_lookup_tool.py`.
- Canonical storage, migration, and bootstrap: `tests/storage/test_migrations.py`, `tests/storage/test_storage_bootstrap.py`, and `tests/storage/test_storage_artifacts.py`.
- End-to-end Agent behavior (live, paid): `tests/e2e/agent_harness/`.

## Agent Harness Benchmark

[Agent Harness Benchmark](agent-harness-benchmark.md) records the local evaluation boundary for real-provider benchmark cases, semantic judging, integrity, measurements, and the offline/live policy.

- **成果查询与解读写入。** AuditQueryService 从 storage.repositories.audit 组合领域记录，AuditExplanationService 追加带证据引用的 Agent 解读。AsyncRead 分别处理列表和详情的过期回包与最新请求。范围、持久化与导航见[成果追溯契约](../20-prd-tdd/audit-center-contract.md)。
