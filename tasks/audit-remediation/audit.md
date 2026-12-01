# 全库简化审计

**全库静态审计完成。744 个仓库文件均已归属，最终覆盖清单有 79 行，18 行 `recommend`、61 行 `skip`，共保留 24 项建议。**

**最值得先做的是知识派生任务的重启恢复。** 恢复代码在数据库分配 ID 前就取走了新任务的 ID。遇到需要补建检索投影的文档时，应用启动可能把空引用交给调度器。仓库已有一个会在返回前分配 ID 的创建接口，修复范围很小。若近期要清理一次失败的正式发布，则应先处理第二项，避免删除旧版本仍需下载的 OCR 包。[派生恢复](../../src/xenix/services/knowledge_derivation_service.py#L431) · [现有创建接口](../../src/xenix/services/storage/repositories/knowledge.py#L693) · [发布清理](../../scripts/publish_oss_release.py#L625)

审计基于工作树 `a101a2e3f1b8`，包含开始时已有的 **39 个已修改文件和 33 个未跟踪文件**。开始和结束时，全部 744 个路径及文件内容、Git 索引和工作树状态的摘要分别相同。全程只读，未运行测试、应用或基准，未修改文件、提交或推送。本回复是唯一审计报告。下文的性能判断以可数的扫描、分配、事务和锁范围为依据，未测量实际耗时。

## 一、确认的建议与实施顺序

以下每项均为 `recommend`，编号就是建议顺位。除第 20 项标为中置信外，其余对**现有代码行为**均为高置信。各项可独立实施，无需先做公共框架或数据库结构迁移。验证栏区分已有证据和实施时还需补的验证。

### 优先处理会产生错误结果、阻断恢复或丢失数据的路径

| 顺位与归属 | 证据、影响与最小实现 | 回归风险与验证 |
|---|---|---|
| **01 · K01　恢复时取得真实任务 ID** | `session.add(job)` 后立即把 `job.id` 放进列表，稍后提交无法修正列表里已取出的空值。调度协调器用这个引用创建必填整数 `JobRow.reference`。复用现有 `KnowledgeRepository.create_derivation`，或统一 flush 后再从行对象投影 ID。公开 `recover_pending() -> list[int]` 可保留。**影响高，投入小，限重启补建路径。** [恢复代码](../../src/xenix/services/knowledge_derivation_service.py#L431) · [ID 分配时机](../../src/xenix/services/storage/identity.py#L47) · [调度引用](../../src/xenix/services/knowledge_job_handlers.py#L64) | 保留既有 attempt 的复用及派发顺序。已有 handler 测试从预置引用开始。补真实数据库场景，含一个已排队任务和一个需要新建 attempt 的文档，验证一次启动即可派发，第二次恢复沿用同一身份。[现有恢复测试](../../tests/knowledge/test_knowledge_job_handlers.py#L91) |
| **02 · B02　按对象所有权清理失败发布** | OCR 包名由 runtime ID 和完整内容摘要组成，多个 tag 可共用同一个 `published/` 对象。清理命令却根据单份 tag manifest 删除除 feed 和 Setup 以外的对象。改成仅枚举失败 tag 独占的版本包和清单。CLI、发布顺序和 manifest 格式均可沿用。**影响高，投入小，限手动发布恢复。** [内容寻址命名](../../scripts/build_knowledge_ocr_runtime.py#L55) · [上传位置](../../scripts/publish_oss_release.py#L506) · [删除集合](../../scripts/publish_oss_release.py#L644) | 权衡是可能留下一份未被引用的归档。已有测试覆盖同 tag 重试；补 A、B 两个 tag 共用 OCR、清理失败的 B，验证 A 仍可下载、B 独占包被删除、live feed 和 Setup 保留，重复清理安全。同步更新恢复手册。[发布测试](../../tests/release/test_release_publication.py#L210) · [恢复手册](../../docs/40-deployment/windows-distribution.md#L115) |
| **03 · M01　让取消与成功收尾竞争同一个持久状态转换** | worker 返回后，服务先读取消状态，再另开事务生成产物并写成功。取消可以在两步间提交，成功路径仍会复制模型、登记结果并覆盖终态。让 `MLTaskRepository` 用含源状态条件的 SQL 更新裁决，由 `MLTaskService` 在成功方事务中登记产物。**影响高，投入中，波及训练、调参、评估和应用。** [检查窗口](../../src/xenix/services/ml_task_service.py#L351) · [成功收尾](../../src/xenix/services/ml_task_service.py#L391) · [无条件写成功](../../src/xenix/services/storage/repositories/ml_tasks.py#L71) | 大文件应先暂存，避免长时间占 SQLite 写锁，竞争失败方回收暂存物。补真实仓储的两种提交顺序，同时核对 MLTask、Job、可见文件、Artifact、派生 Dataset 与自动评估。现有调度取消用的是替身，现有 ML 生命周期用例覆盖成功产出。[取消测试](../../tests/runtime/test_job_scheduler.py#L113) · [产出测试](../../tests/ml/test_ml_execution.py#L133) |
| **04 · M04　关联推荐保留原始输入行号** | 两个 Apriori 后端先过滤空购物篮，再从 1 编号。第一行为空、第二行命中时，导出会把建议归到第一行。读取时保留 `(文件内原始行号, 购物篮)`，Fit 只取购物篮，Apply 直接使用原行号。**影响中高，投入小，仅关联规则模型。** [过滤与编号](../../src/xenix/services/ml/models/association.py#L135) · [交易构造](../../src/xenix/services/ml/models/association.py#L284) | CSV 列和旧 Joblib 兼容，历史错误导出不会自动纠正。补两个文件、前置及中间空篮、重复商品，逐行比对文件名、行号、推荐排名。保留 Fit 的非空交易分母和整份输入全空时的错误。已有通用 Apply 测试，未找到该模型的直接行号断言。[现有生命周期测试](../../tests/ml/test_ml_execution.py#L133) |
| **05 · D01　让规范表头在连续碰撞后仍唯一** | 表头 `[空, column_1, column_2]` 首次分配发生冲突，现有一轮改名后得到 `column_1, column_2, column_2`，随后被赋给真实数据表。把必须用位置名的列作为集合；一个位置名占用了另一列的保留名时，将后者也纳入，直至稳定。只改 `resolve_tabular_schema`。**影响中高，投入小，波及多种导入入口。** [名称分配](../../src/xenix/services/tabular.py#L207) · [单轮修复](../../src/xenix/services/tabular.py#L232) · [注册入口](../../src/xenix/services/dataset_service.py#L735) | 保留已成功输入的名称、顺序和命名来源信息，已注册 Parquet 和已有模型无需重命名。补真实 CSV、大小写变体和普通表头，对照检查结果、落盘列名及按列查询的数据值。[已有真实注册测试](../../tests/ml/test_analysis_profile.py#L49) |
| **06 · M03　只替换边界完整的 SSH 托管区块** | 现有扫描在找不到结束标记时走到文件尾，写回后会丢失后续无关 Host。向导默认可写该配置，代码会留备份。将区块表示为一对已经确认的行边界，完整时替换，未出现标记时追加，不完整或有歧义时在写入前报错。**触发条件窄、后果较重，投入小，仅本机 SSH 配置。** [写回入口](../../src/xenix/services/ml/ssh_worker_setup.py#L192) · [区块扫描](../../src/xenix/services/ml/ssh_worker_setup.py#L257) | 保留其他 Host、注释、换行和备份语义。未找到 `write_ssh_config` 的直接测试。补首次追加、原位更新、缺尾、多标记四例；异常时比较原文件完整字节。[SSH 配置所有权约定](../../docs/20-prd-tdd/adr/0005-ssh-ml-worker-pool.md#L20) |
| **07 · U02　以用户消息写入确认决定 Stop 是否可用** | Harness 写入后发出的确认快照没有采样消息 ID。界面此时已启用 Stop，控制器却仍判定“正在准备”。暂停命令本身只需要线程 ID。让一个活动提交记录表达“待写入确认／已确认”，由该阶段判断停止和失败恢复。公开 UI/Harness 接口可保留。**影响中，投入小，限会话回合控制。** [真实快照](../../src/xenix/services/agent/harness_service.py#L469) · [控制器判定](../../src/xenix/ui/conversation/turn_controller.py#L125) · [界面启用](../../src/xenix/ui/chat_workspace.py#L557) | 保留确认前草稿、一次性确认、跨提交事件隔离及暂停后的最终快照。现有 Stop 场景先发 Thinking。补确认后、首个 Thinking 前点击，断言只暂停对应线程，迟到事件被过滤，最终快照正常解锁。[现有界面测试](../../tests/ui/test_main_window_conversation.py#L439) |
| **08 · K06　两种知识任务派发共用领域收尾** | 派生已将领域行提交为 `running`。其后若 `replace_units` 抛错，本地线程会登记派生失败，统一调度路径只会登记外层 Job 失败，任务中心仍可能读到运行中。让两条路径调用同一个 `run_unit(id)` 处理领域失败；导入也可直接复用已存在的执行与 staging 清理入口。**影响中，投入小至中，限导入与派生执行入口。** [运行态提交](../../src/xenix/services/knowledge_derivation_service.py#L226) · [投影写入](../../src/xenix/services/knowledge_derivation_service.py#L291) · [两条路径](../../src/xenix/services/knowledge_derivation_service.py#L344) · [调度异常处理](../../src/xenix/services/job_scheduler.py#L314) | 保留旧的可读 generation、已成功重放、`superseded` 和已终结行。数据库持续不可写时仍要向外报告失败。已有装配和导入清理测试；补在投影写入处注入一次异常，对照两模式的领域状态、Job、Units/FTS 和重试能力。[现有装配测试](../../tests/runtime/test_application_composition.py#L16) · [staging 测试](../../tests/knowledge/test_knowledge_import_authority.py#L19) |
| **09 · M07　文本检索诊断统一查询行坐标** | Apply 将空文本过滤后压缩 ID 哈希，再把结果恢复为原始行号。诊断却用原始行号索引压缩后的哈希，可能把合法的 B→C 匹配报成自匹配。实际排序和导出已恢复到正确行。最小修正是让诊断接收与结果同坐标的身份序列。**影响中，投入小，仅检索诊断。** [过滤和恢复位置](../../src/xenix/services/ml/text_discovery/engines.py#L523) · [诊断索引](../../src/xenix/services/ml/text_discovery/engines.py#L619) | 维持空行计数、排名、自匹配排除和导出顺序。向既有独立重算用例加入“首行空、后两行 B/C、B 合法匹配 C”，逐条对照 CSV，断言违规数为零。旧分析器可继续读取。[现有输出重算](../../tests/ml/test_ml_text_discovery_service.py#L767) |
| **10 · A02　模型参数使用唯一的规范键** | 训练参数和调参网格先把别名转为规范键，再直接赋值。`regression.ridge` 和它的大写拼法可以静默互相覆盖。解释字段已有碰撞检查。复用这一规则，在创建首项任务前检查参数键冲突和未选模型键。**影响中，投入小，限模型工具输入。** [键归一化](../../src/xenix/services/agent/_model_keys.py#L80) · [已有冲突检查](../../src/xenix/services/agent/_model_tools.py#L75) · [参数消费](../../src/xenix/services/agent/_model_tools.py#L151) | 保留单个别名、默认参数、选择顺序及旧元数据。原来依赖最后一个键覆盖的请求会收到明确错误。训练和调参各补一个冲突用例，并断言错误发生时没有创建任务。[已有模型工具测试](../../tests/agent/test_agent_model_delivery.py#L30) |
| **11 · K01　从活动记录判断工作区是否继续刷新** | `summary()` 从最近 200 项计算活动数，工作区据此停表。一项较旧的导入仍在运行、已有 200 项较新终态记录且无活动索引时，刷新可能提前停止。为工作区和 headed 等待条件提供按 library 查询的 `has_active_work`，保留近期列表及其计数。**影响中，投入小，限知识读路径。** [摘要](../../src/xenix/services/knowledge_task_query.py#L216) · [定时器](../../src/xenix/ui/knowledge_workspace/workspace_dialog.py#L420) · [headed 等待](../../tests/e2e/agent_harness/_infra/headed.py#L523) | 派生按 document 所属库查询，维持已有活动状态含义和列表的 attempt 折叠。补旧活动项被 200 个终态覆盖、仅另一库有任务两例。现有窗口测试覆盖异步生命周期。[现有窗口测试](../../tests/ui/test_knowledge_background_loading.py#L65) |
| **12 · K04　按索引种类汇总全部活动任务** | 一项向量重建运行时可以排入一项关键词重建。状态投影只取最新的一条活动记录，因而可能隐藏仍在进行的向量重建，并转去检查其存储状态。在 `status()` 对全部 queued/running 行的 `index_kinds` 取并集；公开接口仍可保留一个代表任务 ID。**影响中，投入小，限状态投影。** [排队语义](../../src/xenix/services/knowledge_index_service.py#L118) · [当前单行投影](../../src/xenix/services/knowledge_index_service.py#L193) | 保持单项、同类重复排队和跨库行为。扩展现有阻塞式用例，在向量重建未放行时排入关键词重建，检查两类均为 `building`，并且查询没有调用 `inspect_index`。[现有阻塞测试](../../tests/knowledge/test_knowledge_index_service.py#L70) |
| **13 · T03　中断恢复保留已知的预算核算状态** | 基准已把“provider 未报告用量”及原因写入 journal。子进程之后超时或崩溃，父进程只恢复三个数值，可能遗失 `UNVERIFIABLE`。下一付费单元的准入正好依赖该状态。恢复最后持久化的核算状态，同时保留父进程观察到的超时或崩溃结果。**影响中，投入小，限付费验收；大批量运行前可提前。** [写入快照](../../tests/e2e/agent_harness/_infra/runner.py#L201) · [部分恢复](../../tests/e2e/agent_harness/_infra/runner.py#L749) · [下一单元准入](../../tests/e2e/agent_harness/_infra/pytest_plugin.py#L132) | 已报告 tokens 仍是下界，真实超时仍评失败。用已有离线报告入口分别回放“缺用量后超时”“用量完整后超时”“仅见采样开始”，检查评分与下一单元准入。无需改报告版本或运行付费模型。[既有评分政策](../../tests/e2e/agent_harness/_infra/report_policy.py#L319) |

### 降低已确认的重复开销和状态复杂度

| 顺位与归属 | 证据、影响与最小实现 | 回归风险与验证 |
|---|---|---|
| **14 · K04　把网络 embedding 移出目录生命周期锁** | 重建持有整库目录的共享锁时分批请求远端 embedding。同一根目录已有健康 generation 时，检索仍可能被整个重建阻塞。冻结快照和 profile 后在锁外计算，仅在写目录、校验、发布和失败回收时持锁。**影响中高，投入中，限向量存储并发。** [锁范围](../../src/xenix/services/knowledge_semantic_service.py#L261) · [锁内 embedding](../../src/xenix/services/knowledge_semantic_service.py#L279) · [按根共享的锁](../../src/xenix/services/knowledge_vector_store/contracts.py#L53) | 保留发布时的 profile、语料、并发 `force=False` 复查和未发布目录清理。新增“已有 A，重建 B 阻塞，查询 A 仍返回”，再让计算期间语料变化，验证 B 未发布。现有检索用例使用替身，打包 smoke 覆盖真实存储读写。[检索测试](../../tests/knowledge/test_knowledge_retrieval.py#L86) · [存储 smoke](../../src/xenix/services/knowledge_packaged_smoke.py#L225) |
| **15 · J01　把当前会话条件推到作业读取入口** | 默认任务中心每两秒刷新，会先构建全库 Knowledge、ML 和会话标题，再按线程过滤。Knowledge 属于全局，ML 已有来源线程列。具体会话直接跳过 Knowledge，用 SQL 筛 ML，仅取所需标题。**影响随历史增长，投入小，限 Job Center 读路径。** [查询入口](../../src/xenix/services/job_service.py#L62) · [全量标题与任务](../../src/xenix/services/job_service.py#L102) · [轮询](../../src/xenix/ui/job_center.py#L197) | 保留所有会话、未选会话、自动评估继承来源，以及先过滤后分页。测试应证明当前会话路径没有读取 Knowledge、发出的 ML 查询带线程条件，并对照旧结果顺序。[已有分页测试](../../tests/runtime/test_job_service.py#L113) |
| **16 · M06　商品推荐 Apply 按 `base_item` 查找** | 每行输入都遍历旧 Joblib 中的全部推荐记录。加载时一次建立保序分组，匹配成本从 `O(输入行×推荐记录)` 变为 `O(输入行+推荐记录+输出行)`。**批量应用影响中，投入小，仅商品相似推荐。** [模型保存形状](../../src/xenix/services/ml/models/recommendation.py#L395) · [重复扫描](../../src/xenix/services/ml/models/recommendation.py#L428) | 保留旧模型格式、键转换、组内顺序、重复输入、文件和行号。已有业务用例核对推荐结果；补多文件、空商品、未知商品和重复商品，比较完整导出顺序。[已有输出核对](../../tests/e2e/agent_harness/test_ml_recommendation.py#L128) |
| **17 · S05　审计解释与产物关系在单次查询内分组** | 生成每个对象摘要时都扫描全部解释，分页发生在这些工作之后。工件关联也反复按 ID 扫描。让 `AuditCatalog` 在加载时按 `(kind,id)` 分组解释、按 artifact ID 分组任务关联。首片只做解释即可消除 `对象数×解释数` 的匹配。**影响中，投入小至中，限审计 UI 与工具的共享读模型。** [列表循环](../../src/xenix/services/audit_service.py#L62) · [解释扫描](../../src/xenix/services/audit_service.py#L146) · [目录结构](../../src/xenix/services/storage/repositories/audit.py#L33) | 一个工件可关联多项任务。保留摘要选首项、去重时检查所有关联、详情按当前会话优先再按时间和 ID 排序。补多关联、多版本解释及分页对照。首片仍加载全库快照。[详情排序](../../src/xenix/services/audit_service.py#L266) · [已有审计测试](../../tests/audit/test_audit_service.py#L209) |
| **18 · M07　文本分类 Apply 每文件只准备一次推理输入** | 对同一批文本，预测、概率和覆盖证据分别重新分词、规范化及计算指纹，之后又为整体质量事实准备一次。首片按文件共享准备结果，标签和概率复用同一特征矩阵，覆盖率沿用特征出现次数。**影响中，投入小至中，限文本分类 Apply。** [三次准备入口](../../src/xenix/services/ml/models/text_analysis/classification.py#L151) · [实际调用与整批事实](../../src/xenix/services/ml/models/text_analysis/classification.py#L438) | 保留现有 `predict` 接口和旧 Joblib。跨文件去重、摘要及顺序仍按整批计算。补多文件、空文本、重复词、词表外输入，比较预测、概率、覆盖和 digest，并计数准备次数。[已有真实生命周期测试](../../tests/ml/test_ml_text_classification_service.py#L175) |
| **19 · U04　展开详情时才生成 Markdown** | 时间线快照重建全部条目。工具结果和连接重试默认折叠，但都会先解析 Markdown、调用 `setHtml`，再隐藏浏览器。保留现有控件，仅在展开或已展开内容更新时填充。**长会话影响中，投入小，限两个条目视图。** [时间线重建](../../src/xenix/ui/conversation/timeline.py#L137) · [工具详情](../../src/xenix/ui/conversation/widgets/items.py#L163) · [连接详情](../../src/xenix/ui/conversation/widgets/items.py#L272) | 展开时必须使用最新事件、当前语言和原链接。已有一项测试直接读取隐藏内容，应先展开再断言；原生测试在展开前查找控件，应保留。补折叠时转换次数为零的断言。[详情契约](../../tests/ui/test_chatbot_contract.py#L149) · [原生交互](../../tests/ui_native/native_window_smoke.py#L86) |
| **20 · D04　按输出验证契约读取 Parquet，置信中** | DuckDB 已取得列和行数并成功 COPY，随后为检查 `width` 用 Polars 全量解码临时文件。若发布前的承诺是文件有可读 schema 且至少一列，可改成读取实际文件的 schema。**大输出影响中，投入小，限 transform 发布前检查。** [COPY 与移动顺序](../../src/xenix/services/data_transform.py#L469) · [宽度检查](../../src/xenix/services/data_transform.py#L508) · [实际全读](../../src/xenix/services/tabular.py#L78) | 这会失去对“footer 正常、数据页损坏”的提前发现。**实施前置是确认这里是否承担逐页可解码保证**；若承担，保留全读。保留先验后移，补零行有列、损坏 footer、失败不留下最终文件，并沿用成功结果的实际回读。[现有 transform 测试](../../tests/ml/test_data_transform_service.py#L110) |
| **21 · L02　每个多工具响应批量预留 ID** | 暂存一个响应的工具调用时，持有 pending 锁，逐项打开数据库会话并提交一次 ID 预留。现成 `reserve_ids(count)` 已支持批量。校验完调用后按数量一次预留、按原顺序配对。**影响限多工具响应，投入小。** [逐项预留](../../src/xenix/services/llm/conversation.py#L689) · [批量接口](../../src/xenix/services/storage/identity.py#L35) | 零工具响应跳过预留，保留各调用独立身份、顺序及允许空号的语义。现有测试会一次请求两个工具；补一次事务、纯助手响应零次事务及历史重载后结果配对检查。[现有多工具场景](../../tests/agent/test_agent_harness_first_slice.py#L57) |
| **22 · M06　协同推荐只持久化非零相似度边** | 拟合给每个候选商品对保存权重，含共同评分不足等原因产生的零值。评分和多样性计算都已经把缺边解释为零。只省略确切的零可减少新模型字典及序列化体积。**收益依赖稀疏程度，投入小，仅协同推荐模型。** [写入全部边](../../src/xenix/services/ml/recommendation_evidence.py#L824) · [评分读取](../../src/xenix/services/ml/recommendation_evidence.py#L172) · [多样性读取](../../src/xenix/services/ml/recommendation_evidence.py#L765) | 拟合仍枚举全部商品对，旧稠密模型继续可读。保留冷启动、并列排序、排名和多样性。用低重叠语料比较稠密与省零两种表示的完整结果、digest 和实际存储条数。[已有独立推荐指标核对](../../tests/ml/test_ml_recommendation_service.py#L626) |
| **23 · M03　设置页与调度共用有效容量计算** | 设置页累加所有 `enabled` worker 的槽位；调度还考虑池开关、本机开关、SSH 验证和全池上限。两台各 4 槽、池上限 1，可显示 8 个执行槽。让设置模型统一算可派发成员和有效容量，由界面与池共同使用。**影响为配置展示，投入小。** [显示计算](../../src/xenix/ui/settings/ml_workers.py#L45) · [并发上限](../../src/xenix/services/ml/worker_pool.py#L36) · [成员准入](../../src/xenix/services/ml/worker_pool.py#L121) | 调度在零容量时返回至少 1，以便任务进入可解释的失败路径；界面应能显示 0。保留关闭池后的本地语义。已有设置页控件测试；补池上限、未就绪 SSH、零容量和关闭池四例。[现有设置页测试](../../tests/ui/test_settings_dialog.py#L55) |
| **24 · L02　按已知 pending ID 撤销交换** | 六个内部调用者都有具体 ID。清理仍扫描活跃交换和该线程的 provisional 行，移除对象后又设置 `cancelled`。按主键核对线程及 provisional 类型，删除事务成功后再按 ID 移除内存能力，可删去当前无人调用的“整线程清理”分支。**影响为取消和失败路径的可理解性，投入小。** [调用点](../../src/xenix/services/llm/conversation.py#L495) · [清理实现](../../src/xenix/services/llm/conversation.py#L897) · [迟到回调检查](../../src/xenix/services/llm/conversation.py#L555) | 删除失败须保留内存能力；最终消息已提交、后续读快照失败时须撤销能力且保留最终消息。补两个失败分支和迟到回调。用户点击 Stop 走线程暂停，二者应继续区分。[已有暂停后重提测试](../../tests/agent/test_agent_harness_first_slice.py#L438) |

## 二、最终覆盖清单

下表是本次审计的覆盖契约。**74 行拥有文件，合计 744 个唯一路径；K06 独立拥有三个服务中的派发逻辑；另 4 行记录本机忽略目录的审查决定。** 文件所有权与验证证据分别计数，一份测试可以为多个子系统提供证据。

为便于查找，桌面根为 `src/xenix/`，服务根为 `src/xenix/services/`，UI 根为 `src/xenix/ui/`。表中省略 `.py` 的名称是相应根下的 Python 模块。测试列的短名对应 `tests/` 下的同名 `test_*.py`。`#` 指向上面的完整建议。

### 桌面运行时、平台与界面

| ID · 子系统 | 所有权边界与关键文件 | 公开入口、主要消费者、既有验证 | 状态与判断 |
|---|---|---|---|
| P01 应用启动与装配 | 桌面 `main`、`app`、`application_*`、包初始化及服务 `lazy_services` | `main → build_main_window → build_workbench_window`，`ApplicationLifetime.close`；`application_composition`、`application_lifetime`、`lazy_services` | `skip`。装配、延迟构造和部分启动失败的释放各有明确责任。 |
| P02 路径、隔离与单实例 | 桌面 `config`、`runtime_profile`、`single_instance`、`packaged_runtime`、`resources.py` | `resolve_runtime_profile`、`AppPaths`、`SingleInstanceGuard` → launcher/bootstrap；`runtime_profile`、`packaged_runtime` | `skip`。隔离运行、持久开发目录和冻结进程有不同生命周期。 |
| P03 异常、日志与观测 | 桌面 `exceptions`、`logging`、`observability`，`scripts/create_diagnostic_bundle.py` | `report_exception`、usage journal、诊断包 CLI → 应用和 LLM；`exception_dialog`、`diagnostic_bundle`、Harness 用量用例 | `skip`。用户异常、追踪和有界用量记录的消费者不同。 |
| P04 构建身份与试用 | 桌面 `release_config`、`build_info`、`trial_lock` | `load_release_config`、`check_trial_lock` → 打包和启动；release identity 及打包入口为相邻证据 | `skip`。构建配置、生成投影和本机试用状态的有效期不同。 |
| P05 软件更新 | 服务 `update_service`、`update_backup`，UI `software_update`、`about_dialog` | `check/download/apply` → About、设置页、活动协调器；`update_service`、`runtime_activity` | `skip`。下载进度、用户确认重启和备份有独立状态。 |
| P06 本地化 | 桌面 `i18n`、`translations/*.ts`、`scripts/{update,compile}_translations.py` | `TranslationManager.set_locale`，Qt 抽取与 `.qm` 编译 → 所有桌面视图；设置页语言切换测试 | `skip`。源目录和编译产物的所有者明确。 |
| P07 Windows 子进程树 | 服务 `windows_process_tree.py` | `arm_current_process_tree` → Knowledge import worker；真实子进程导入与 packaged smoke 为相邻证据 | `skip`。Job Object 句柄须活到进程退出，缩短生命周期会影响子进程清理。 |
| U01 主窗口与会话工作区 | UI `main_window`、`chat_workspace`、`windows/**` 及 UI 包入口 | `MainWindow`、`ChatWorkspace`、`AuxiliaryWindowCoordinator` → 桌面装配；`main_window_conversation`、`auxiliary_windows` | `skip`。跨线程草稿、队列及窗口生命周期保留在工作区；Stop 判定归 U02。 |
| U02 回合控制与执行器 | UI `chatbot`、`conversation/{execution,turn_controller}` | `ThreadDetailView`、`begin/route/fail/stop_disposition` → `ChatWorkspace`；`ui_models`、`main_window_conversation` | `recommend` #07 |
| U03 输入、编辑与排队 | `conversation/{__init__,clipboard,composer,message_editor,queue_panel,shortcuts}` | `ChatComposer`、`UserMessageEditor`、`QueuedMessage` → 工作区；`chatbot_contract`、`main_window_conversation`、`settings_dialog` | `skip`。剪贴板校验、草稿和已排队输入有不同生命周期。 |
| U04 时间线与详情渲染 | `conversation/{timeline,presentation}`、`conversation/widgets/**`、`markdown_renderer` | `render_events`、`apply_chatbot_event`、`set_event` → 会话视图；`chatbot_contract`、`markdown_renderer`、原生 smoke | `recommend` #19 |
| U05 历史与标题 | `history/**`，关键为 `panel.py` | `HistoryPort`、`HarnessHistoryAdapter`、`HistoryPanel` → 主窗口；`history_panel`、`connected_conversation_acceptance` | `skip`。删除、关闭窗口和迟到标题回调已有独立失效语义。 |
| U06 审计与任务窗口 | `async_read`、`audit_center`、`job_center`、`widgets/task_log_view` | `refresh/focus_task/focus_reference` → 辅助窗口协调器；`audit_center`、`job_center` | `skip`。定时刷新与用户新查询的过期结果处理不同；后台查询成本分别归 J01、S05。 |
| U07 设置与配置向导 | `settings/**`、`ssh_worker_setup_wizard`、`widgets/column_selection` | `SettingsDialog` 与各 editor → 辅助窗口、配置服务；`settings_dialog`、`settings_presentations`、`embedding_settings` | `skip`。草稿、应用设置和异步状态分开；容量规则归 M03。 |
| U08 知识工作区 | `knowledge_workspace/**`、`knowledge_index_ui`、`knowledge_index_status`、`ocr_deployment_tasks` | `KnowledgeWorkspaceDialog`、任务队列、导入日志、索引/OCR 查询 → 知识服务；`knowledge_background_loading`、`settings_presentations` | `skip`。窗口隐藏与后台完成可独立发生。刷新资格归 K01。 |
| U09 UI 诊断协议 | `diagnostics/{capture,schema,snapshot}` 及包入口 | `capture_ui_artifacts`、`capture_ui_snapshot` → UI Lab 和 pytest 插件；`ui_artifacts`、`ui_artifact_failure_probe` | `skip`。QObject 所有权树与 layout 树表达不同关系。 |
| U10 视觉基础与启动画面 | `design`、`icons`、`native_widgets`、`layout_debug`、`semantic_identity`、`startup_splash`，桌面 `resources/**` 中的图像/QML 及根图标 | `apply_theme`、`identify`、`StartupSplash` → 应用启动和控件；UI Lab、`semantic_identity`、原生 smoke | `skip`。已纳入未跟踪的设计模块和 SVG；当前分工有实际消费者。 |

### 存储、数据处理、Agent 与 LLM

| ID · 子系统 | 所有权边界与关键文件 | 公开入口、主要消费者、既有验证 | 状态与判断 |
|---|---|---|---|
| S01 SQLite 基础、身份与迁移 | `storage/{bootstrap,database,identity,layout,models}`、包入口、`storage/migrations/**` | `initialize`、`reserve_ids`、`run_migrations` → 所有持久化服务；`storage_bootstrap`、`migrations`、`audit_migration` | `skip`。历史迁移边是兼容契约，当前 ID 分配也已有可复用入口。 |
| S02 业务仓储 | `storage/repositories/{__init__,artifacts,column_bindings,datasets,ml_tasks,projects,trained_models}` | 各 repository → Dataset、MLTask、Artifact 服务；storage、ML 生命周期与 audit producer 测试 | `skip`。ML 条件更新是 #03 的实现范围，由 M01 对终态及产物整体负责。 |
| S03 会话仓储 | `storage/repositories/agent_conversations.py` | `ConversationRepository` 的追加、后缀删除、删线程 → LLM Conversation；Harness 和迁移测试 | `skip`。删除顺序受 ToolCall/ToolResult 引用约束。 |
| S04 知识仓储与投影身份 | `storage/repositories/knowledge.py`、`storage/knowledge_projection.py` | `replace_units`、`load_projection_snapshot`、`create_derivation` → 知识派生和索引；迁移、恢复及检索测试 | `skip`。快照、指纹和当前身份各有校验用途；#01 可直接使用已有接口。 |
| S05 审计查询与解释 | `audit_contracts`、`audit_service`、`storage/repositories/audit` | `AuditQueryService`、`AuditExplanationService` → Audit Center 和 Agent 工具；`audit_service`、`audit_producers` | `recommend` #17 |
| D01 表格、注册与导出 | `tabular`、`dataset_inspection`、`dataset_service`、`dataset_export_service` | `register_dataset`、附件检查、schema 解析、导出 → Harness、转换和 ML；`analysis_profile`、`data_transform_service`、audit producer | `recommend` #05 |
| D02 Artifact 与链接 | `artifact_service`、`link_router` | `register_artifact`、`resolve_uri`、`activate` → 产物服务、会话和审计窗口；`storage_artifacts`、`chatbot_contract` | `skip`。Dataset 身份、Artifact 身份和文件路径的区分有产品意义。 |
| D03 清洗与预处理执行 | `data_cleaning`、`cleaning/**`、`preprocessing_worker` | `clean_dataset`、操作目录、worker dispatch → 数据工具及转换服务；`data_cleaning_service`、`ml_foundation_profile_cleaning` | `skip`。分组操作各自修改表及报告；改为大注册表没有消除验证责任。 |
| D04 SQL 查询与变换 | `data_transform.py` | `DuckDbSqlValidator`、`DataQueryTransformService.query/transform` → 数据工具及预处理 worker；`data_transform_service` | `recommend` #20，有明确验证契约前置 |
| D05 数据分词 | `data_tokenization`、`data_tokenization_contracts` | `tokenize_dataset`、`TextPreparationInput` → 数据工具和模型准备；`data_tokenization`、文本模型服务测试 | `skip`。独立派生数据集与模型内保留的预处理契约各有用途。 |
| D06 图表与词云 | `analysis_graph/**`，含 `contracts`、`service`、`vegalite`、`wordcloud`、`svg` | `graph_dataset` → 分析工具、packaged smoke；`audit_producers`、图表业务基准 | `skip`。两条渲染路径的输入、限制与输出证据不同。 |
| D07 独立分析进程 | `analysis_lambda`、`analysis_lambda_worker` | `run_lambda`、`--analysis-lambda-worker` → 开发和打包 launcher；未找到直接测试 | `skip`。单独入口仍存在，设计记录明确保留此服务；仅凭 Agent 未注册不足以删除。 |
| D08 数据画像 | `analysis_profile.py` | `AnalysisProfileService.profile_dataset` → Agent 分析工具；`analysis_profile` | `skip`。列事实、相关性上限、截断和不可用信息是公开输出。 |
| L01 AI 配置与 provider | `ai_providers`、`ai_settings`、`llm/{providers,service}` | `AISettingsService`、`LLMService.complete/stream` → Harness 和设置页；`model_switching`、`embedding_settings` | `skip`。旧配置迁移还要保留向量空间指纹；流式和整包响应各有输入边界。 |
| L02 规范会话 | `llm/{__init__,conversation,conversation_messages,conversation_models,conversation_titles,conversation_usage,messages}` | `LLMConversationService` 的 append、sample、stage、finalize、pause → Harness；`agent_harness_first_slice`、`model_switching` | `recommend` #21、#24 |
| L03 工具协议、schema 与分页 | `llm/{tool_protocol,tool_registry,tool_schema,tool_result_page_store,xenix_table_text}` | `AgentToolRegistry.invoke`、provider schema 投影、分页读取 → 会话采样与具体工具；`tool_result_pagination`、Harness 测试 | `skip`。执行期严格模型、provider 可接受的 schema 和历史结果表示有不同约束。 |
| A01 Harness 与事件投影 | `agent/{__init__,composition,harness_service,chatbot_events}` | `submit_user_turn_stream`、快照投影和暂停 → 工作区及 headless 基准；`agent_harness_first_slice`、会话 UI 测试 | `skip`。实时协调和规范会话写入各有所有者，工具组须原子收敛。 |
| A02 领域工具与激活目录 | `agent/{tools,tool_catalog,tool_inputs,tool_presentations,_tool_common,_analysis_tools,_data_tools,_model_tools,_model_keys,_model_feedback,audit_tools,knowledge_tool}` | `build_agent_tools`、按名激活、领域适配 → Harness 和 LLM registry；`agent_model_delivery`、`knowledge_lookup_tool`、audit tools | `recommend` #10 |
| A03 技能与生成目录 | `agent/skill_catalog.py`、`agent/skills/**`、`scripts/agent_skills.py` | `build_catalog` → 生成 `catalog.json` → `AgentSkillCatalog` 与资源读取工具；Harness 历史重载/分页用例 | `skip`。技能正文和资源拥有内容，生成目录拥有打包投影。 |

### 作业、机器学习与知识系统

| ID · 子系统 | 所有权边界与关键文件 | 公开入口、主要消费者、既有验证 | 状态与判断 |
|---|---|---|---|
| J01 调度、作业视图与活动租约 | `job_scheduler`、`job_service`、`job_status`、`runtime_activity` | `enqueue/request_cancel`、`list_jobs`、活动租约 → ML、Knowledge、更新和 Job Center；`job_scheduler`、`job_service`、`runtime_activity` | `recommend` #15。保留 ML 重启不重放和 Knowledge 恢复的差异。 |
| M01 ML 任务生命周期 | `ml_task_service`、`ml_job_handler` | `run_task`、取消和本地收尾 → scheduler、MLService；`ml_execution`、各模型服务测试 | `recommend` #03 |
| M02 ML 业务编排 | `ml_service/**`，含 `service`、`contracts`、`column_binding`、`preparation` | `fit_with_evaluate`、`tune_with_evaluate`、Apply、角色绑定 → 模型工具；`ml_execution`、各族 service 测试 | `skip`。绑定快照、运行请求和保留模型各有后续消费者。 |
| M03 worker 配置、选取与 SSH 设置 | `ml/{worker_settings,worker_pool,ssh_worker_setup}` | `MLWorkerPool`、`SshWorkerSetupService` → MLTask、设置页和向导；`settings_dialog`、ML runner 相邻测试 | `recommend` #06、#23 |
| M04 通用表格模型与执行操作 | `ml/{dataset_loader,preparation,evaluation}`、`ml/operations/**`、`ml/models/base/**`、模型 `classification/regression/anomaly/association` 及包入口 | 四类 worker 操作、各族 `fit/tune/evaluate/apply` → registry 与 MLTask；`ml_execution`、`ml_registry` | `recommend` #04。评估训练模型与全量重训模型保留独立。 |
| M05 时间序列 | `ml/forecast_preparation`、`ml/models/forecasting/**` | 面板准备、滚动评估、未来预测 → MLService；`ml_forecasting_engine`、`ml_forecasting_service` | `skip`。时间频率、分组对齐、模型预算和验证窗口分别约束不同失败。 |
| M06 推荐模型 | `ml/recommendation_evidence`、`ml/models/recommendation` | 商品相似推荐、个性化协同推荐 → ML registry；`ml_recommendation_engine/service`、两类业务基准 | `recommend` #16、#22 |
| M07 文本模型 | `ml/{text_preparation,text_classification_evaluation}`、`ml/models/_text_helpers`、`ml/models/text_analysis/**`、`ml/text_discovery/**` | 文本分类、聚类、主题、检索 → ML registry；分类与发现的 engine/service 测试 | `recommend` #09、#18 |
| M08 表格聚类证据 | `ml/models/clustering.py`、`ml/clustering_evidence.py` | `fit_with_evidence`、`predict_with_retained_labels`、质量/稳定性/原尺度画像 → 聚类服务；`ml_clustering_trustworthiness`、`ml_clustering_service` | `skip`。保留标签映射会影响 Apply，DBSCAN 噪声与 KMeans 的验证语义也不同。 |
| M09 ML 契约与目录 | `ml/{contracts,types,registry,trained_model_metadata,digests}` | `list_model_catalog`、`get_model_service`、保留模型元数据 → 工具、编排、worker；`ml_registry`、`agent_model_delivery` | `skip`。公开能力声明、worker 输出与本地最终产出属于不同阶段。 |
| M10 本地/SSH 执行桥 | `ml/{execution,remote_worker}` | `LocalMLWorkerRunner.run`、SSH runner、远端入口表 → `MLWorkerPool`；`ml_execution` 为相邻证据 | `skip`。本地 spawn、远端路径改写和本地结果确认承担不同责任。远端命令运行中的取消也不能靠合并状态字段解决。 |
| K01 知识文档与任务生命周期 | `knowledge_import_service/**`、`knowledge_{service,workspace_service,document_lifecycle_service,derivation_service,storage_maintenance,import_storage_maintenance,job_handlers,task_query,task_logs}`；派发方式归 K06 | 导入、重试、恢复、删除、检索、工作区状态 → 桌面、工具、Job Center；`knowledge_import_authority`、`knowledge_job_handlers`、`knowledge_retrieval` | `recommend` #01、#11 |
| K02 格式探测、解析与导入 worker | `knowledge_pipeline/**`、`knowledge_formats`、`knowledge_pdf`、`knowledge_import_worker` | `FileProbe → FormatNormalizer → ParserRouter → ParseExecutor` → 导入服务；`knowledge_anydoc_pipeline`、`knowledge_import_authority` | `skip`。探测、路由、解析和父进程发布验证不同事实。 |
| K03 原始与规范内容存储 | `knowledge_canonical`、`knowledge_content_store` | `freeze`、snapshot、stage、publish、read → 导入、派生、维护；`knowledge_import_authority`、packaged smoke 回读 | `skip`。源文件、规范代际和可重建投影的所有权有实际恢复用途。 |
| K04 向量索引与 embedding | `knowledge_vector_store/**`、`embedding_service`、`knowledge_{index_service,semantic_service}`；派发方式归 K06 | `enqueue_rebuild/request_status/rebuild_generation/search` → 知识检索、工作区和设置；`knowledge_index_service`、`knowledge_retrieval` | `recommend` #12、#14 |
| K05 OCR 部署与运行会话 | `paddle_ocr/**`，含 `bundle`、`contracts`、`deployment`、`session` | 安装、校验、`open_session/recognize` → 设置、解析和 packaged smoke；`knowledge_ocr_runtime`、设置页状态测试 | `skip`。部署状态、已验证 runtime 和活跃进程的生命周期不同。 |
| K06 知识任务双派发 | 导入、派生和索引服务中 `scheduler=None` 分支、私有队列、线程、`_submit/_worker_main/run_unit` 及对应关闭逻辑 | 桌面走统一 scheduler，部分 headless、smoke 和测试走独立或手动模式；`knowledge_job_handlers`、`knowledge_index_service`、真实导入 smoke | `recommend` #08 |
| K07 原生 OCR 桥与构建 | `native/knowledge_ocr/**`、`scripts/build_knowledge_ocr_runtime.py`，含 C++、CMake、补丁、锁、notices | `RunProtocol`、`Engine.Initialize/Recognize`、构建/验证 catalog → Python OCR session 与发布包；`knowledge_ocr_runtime`、packaged smoke | `skip`。构建端锁定输入和消费端校验发布物均有独立价值。共享包删除归 B02。 |

### 测试、工具、发布、官网与历史材料

| ID · 子系统 | 所有权边界与关键文件 | 公开入口、主要消费者、既有验证 | 状态与判断 |
|---|---|---|---|
| T01 启动器、smoke 与测试基础 | `scripts/{run_dev,run_packaged,run_pytest,verify_packaged_smoke}`、桌面 `smoke_checks`、服务 `*_packaged_smoke`、`tests/{__init__,conftest,support/**}` | PDM dev/test/smoke 与冻结程序入口 → 开发和 CI；`launcher_evidence`、`packaged_runtime`、各 smoke 断言 | `skip`。源码和发行包需验证不同运行环境。 |
| T02 UI Lab 与 Qt 测试 | `scripts/ui_lab/**`、`tests/ui/**`、`tests/ui_models/**` | 场景 registry、gallery、capture、pytest evidence plugin → 开发与 CI；`ui_lab`、`ui_artifacts`、失败捕获测试 | `skip`。合成场景、真实控件和失败阶段取证有明确用途。 |
| T03 业务基准执行 | `tests/e2e/**` 中除 T06 外的 runner、budgets、headed、judge、cases、fixtures、authoring，两个 `run_agent_harness*` CLI 和 benchmark workflow | 业务请求 → 真实工作台/无界面运行 → 冻结证据与 journal；检查了 case oracle、预算准入和中断恢复 | `recommend` #13 |
| T04 运行时与架构测试 | `tests/runtime/**` | pytest → composition、生命周期、架构边界、日志包、scheduler、更新 | `skip`。这些断言分别保护依赖方向和运行行为。 |
| T05 ML 测试及领域数据 | `tests/ml/**`、`tests/fixtures/**` | engine、service、独立计算及固定输入 → pytest 和模型验收 | `skip`。独立 oracle 保留了发现生产算法错误的能力。 |
| T06 离线报告政策与 Judge 校准 | `_infra/{report_policy,judge_calibration,calibration_manifest}`、两个校准/评估 CLI、三份校准 JSON | `evaluate_characterization/evaluate_formal_acceptance/compare_report_cohorts`、校准报告读写 → 保存报告复评 | `skip`。运行成败、语义评分、证据可比性和旧版本资格需要分别判断。 |
| T07 数据库回归测试 | `tests/storage/**` | 历史 schema、迁移、bootstrap、Artifact → pytest | `skip`。历史 fixture 不应由当前 ORM 直接生成。 |
| T08 发布回归测试 | `tests/release/**` | package、冻结运行时、身份、内存 OSS store → pytest 与发布门禁 | `skip`。跨 tag 清理缺例已记入 #02。 |
| T09 审计领域测试 | `tests/audit/**` | 领域生产者与审计服务/工具的真实会话范围、解释、引用 → pytest | `skip`。服务读模型优化的验收归 #17。 |
| T10 Agent 与 LLM 测试 | `tests/{agent,llm}/**` | Scripted provider、真实 registry、模型交付、分页 → pytest | `skip`。覆盖规范交换、用户交付与协议分页三个不同边界。 |
| T11 知识领域测试 | `tests/knowledge/**` | 真实导入 worker、解析、检索、索引、OCR、投影与 handler → pytest | `skip`。发现的替身覆盖缺口已分配给相应建议。 |
| T12 原生桌面验收 | `tests/ui_native/native_window_smoke.py` | 原生窗口中的按钮、可见性和交互 → 桌面验收 | `skip`。折叠控件存在性是 #19 须保留的既有断言。 |
| B01 桌面构建与 CI | `package_app`、`package_velopack`、`pyinstaller_hooks/**`、`xenix.spec`、native CI、timings 脚本、PDM/Python/.NET 配置与锁、`release.toml` | 构建时生成 release 配置、收集 QML/依赖、组装 bundle → CI/Velopack；`package_app`、`packaged_runtime` | `skip`。构建输入、临时投影和打包后验收的边界清晰。 |
| B02 发布与恢复 | `scripts/{verify_release_identity,write_release_manifest,publish_oss_release,audit_release_controls}`、native release workflow | tag 身份 → manifest → OSS 不可变对象、Setup、feed 与清理；`release_identity`、`release_publication` | `recommend` #02 |
| W01 官网前端 | `website/index.html`、`src/{main.ts,styles.css,vite-env.d.ts,lib/config.ts}`、`public/images/**` | 轮播、联系表单 → `POST /api/xenix/download`；`verify-dist` 检查产物，未发现表单交互测试 | `skip`。单页仅有一个轮播索引及一次表单提交。 |
| W02 官网 API 与 D1 | `website/src/worker/index.ts`、`website/drizzle/**` | `/api/health`、`POST /api/xenix/download` → 前端，D1 唯一联系人约束；构建检查，无直接端点用例 | `skip`。联系信息规范化及重复写入约束已有明确所有者。 |
| W03 官网构建与部署 | `website/scripts/**`、Vite/TS/Wrangler 配置、包锁和环境样例、三个 website workflows | `check`、`build:worker`、预览/生产部署 → Pages、Worker、D1；`verify-dist`、dry-run 配置入口 | `skip`。预览域、生产路由和本地绑定确有差异。 |
| H01 历史 ML 程序 | 根 `ml/**` 的 29 个脚本，含分类 10、回归 13、关联 3、聚类 2、推荐 1 | 各脚本直接读取数据和训练；当前原生 registry 无导入，未发现独立回归套件 | `skip`。整合历史示例不能简化当前产品执行路径。 |
| H02 路演取证 | `tasks/roadshow-software-evidence/**`，含采集、重采、比较、打包和核验脚本 | `capture_runtime`、`run_comparison`、`round2_*` → 路演材料；有产物核验脚本 | `skip`。固定场景与材料归属清楚，属于一次性证据。 |
| H03 MVP 视觉预览 | `tasks/mvp-ui-productization/**` 的 packet、canvas、HTML、CSS、图像 | `preview/index.html` → 两个方向预览；无自动测试 | `skip`。已与生产主题 U10 分开计入。 |
| G01 项目知识与治理 | 根说明/许可、`docs/**`、仓库与源码 `AGENTS.md`、`svc.json`、issue 模板、版本控制和编辑器共享配置、`tasks/README.md` | PRD、跨单元契约、ADR、单元设计、部署手册 → 实现和运维；以源码与测试交叉核对 | `skip`。发布恢复手册的具体修正随 #02。 |
| H04 本机历史诊断 | 被忽略的 `tasks/diagnose-missing-target-column/{classification,regression}/**`，21 个 Python 文件 | 两个独立分析入口及数据加载、指标、解释程序；无当前产品调用或测试入口 | `skip`。历史诊断材料。 |
| H05 本机研究与回放 | 被忽略的 `tasks/improve-260809/` 教材样例、私有证据和历史运行目录，178 个 Python 文件 | 示例、材料生成与留存回放；不在当前发布或 CI 入口 | `skip`。按来源和消费者核对；未将历史实验计作产品实现。 |
| H06 本机旧算法素材 | 被忽略的 `tasks/ml-service-optimizations/assets/**`，13 个 Python 文件 | 聚类预处理、旧模型、文本分析示例；无当前 registry 调用 | `skip`。保留对照价值。 |
| G02 本机开发配置与生成物 | `AGENTS.local.md`、本机 Codex/VS Code/Ryugi 配置、`fixtures/data`、忽略的目录索引与编译翻译 | 本机运行、调试或由 A03/P06/B01/W03 生成；无独立产品接口 | `skip`。虚拟环境、依赖安装目录、缓存、构建输出和运行数据按其生产者核对。 |

## 三、去重、取舍与终审记录

- **同一现象有不同所有者。** #11 解决“还有没有活动工作”，#12 解决“哪些索引类型正在工作”，#14 解决“查询是否被网络重建挡住”。三者可以独立构造反例。#15 的作业列表和 #17 的审计列表也分别消费不同关系，无需引入共同查询框架。
- **同一算法家族也可能需要分开改。** #16 优化商品相似推荐的 Apply 查找，#22 优化协同推荐模型的持久表示。#09 修正文本检索的诊断坐标，#18 降低文本分类推理成本。每项都有单独的验收条件。
- **已合并的重复项。** ML 的终态覆盖与幽灵产物合并为 #03；工具详情与连接重试的隐藏 Markdown 合并为 #19；训练参数与调参网格的别名冲突合并为 #10。每项只保留一个权威所有者。
- **已剔除的弱建议。** 正常 Harness 会在整个工具交换收敛后投影，未找到“无结果的 pending 工具被用户看成成功”的正常路径。文本分类和发现的分组实现虽相似，但业务键、组摘要和切分身份不同。Qt 摘要文案中的部分显式分支还是翻译抽取来源。三处均未建议为统一外形而重写。
- **覆盖复查补出的边界。** 首版有 59 行。重新按 Git 清单、调用入口、生成物生产者和测试消费者核对后，单列了知识双派发、表格聚类证据、离线报告与校准、远端执行桥、Windows Job Object、原生 OCR 构建，以及独立测试和本机历史材料。知识双派发补审得出了 #08。
- **验证过程与限制。** 分批使用最多三个只读工作代理；其余边界由协调者直接审查。协调者逐项回查候选的生产代码、消费者与已有测试。最后分别进行了覆盖遗漏、重复与所有权、实质收益与过度抽象、报告字段与验收判据、优先级与依赖五次独立复查。744 个文件的唯一归属复算结果为 **遗漏 0、额外 0**。首尾文件内容摘要均为 `28fb6e913b26ae03d951e8c7451d0e3e9a584c3b220c20fb731cfb843eb4532e`。

按实施收益，**#01、#02、#04 是三个范围小、可分别验收的首片**。#03 的影响更大，应把“终态赢家、公开结果和本地文件一致”作为完整交付条件。#20 则应等发布前验证契约明确后再动。
