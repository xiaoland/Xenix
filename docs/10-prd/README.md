# Xenix Product Truth

## Purpose and Pressure

The current Xenix desktop edition is a local workbench for non-technical business users, primarily
business and marketing staff. It turns tabular data into decision-ready analysis
through conversation, without requiring users to operate a data stack, choose
algorithms, or translate technical outputs on their own.

The product pressure is to preserve business meaning while reducing analytical
friction. Xenix should help users understand what the data says, what action it
supports, and what uncertainty remains.

## 下一阶段的发行形态

| 版本 | 使用入口与用户承诺 |
| --- | --- |
| Headless | 由调用方通过 HTTP API 控制 Xenix。当前运行形态是单工作区 Linux 服务，本次消费版建设期间冻结。 |
| 消费版 | 面向个人用户的桌面应用。工作区保存在设备上，用户登录后使用托管服务 Xenix AI，并在客户端查看余额与用量、购买商品和跟踪订单。 |
| 自部署版 | 延续当前桌面产品。用户自行运行、保管工作区和配置模型供应商，本次消费版建设期间冻结。 |

三种形态复用同一套分析运行时。桌面版共用工作台。下面的完整功能范围以自部署版为基线。构建和部署入口见 [Product Editions](../40-deployment/product-editions.md)。

桌面产品在简体中文中称「择析」，繁体中文中称「擇析」，其他语言用 Xenix。启动页的定位是「懂生意的数据智能体」（The data agent for your business）。自部署版在启动页、「关于」和新建分析页的产品名旁标注「企业版」，消费版不显示该标识。

## Claims and Evaluation

| Product claim | Rationale | Observable success | Expected evidence |
| --- | --- | --- | --- |
| Conversation is the primary work surface. | Business users should express goals in their own language. | A user can attach tabular data, ask a business question, and continue the work in one conversation. | Integrated conversation, attachment, and history coverage. |
| Data preparation preserves the source and produces explicit derived data. | Cleaning or reshaping must not silently destroy the original business record. | Prepared results are registered separately and remain available to later analysis. | Data-service and lineage contract coverage. |
| Results are explained in business terms and remain reviewable. | Metrics and model names alone do not support decisions. | The conversation explains meaning, actions, risks, and limitations; material outputs open as local artifacts. | Agent acceptance and artifact-activation coverage. |
| Reusable analyzers can be trained and applied without exposing algorithm plumbing. | Repeated business analysis should not require a notebook or ML interface. | A user can prepare roles, train or tune an analyzer, and apply the retained analyzer to compatible data. | Model-lifecycle integration coverage. |
| The self-deployed edition keeps product state and canonical outputs locally authoritative. | Optional remote capacity must not turn Xenix into a hosted backend. | Local services retain conversation, task, dataset, model, and artifact authority when remote ML execution is used. | Storage, worker, and artifact boundary coverage. |
| 消费版提供托管模型与可查看的积分。 | 用户打开 Xenix 就能开始工作，通过同一账号了解和管理 AI 用量。 | 用户可用手机号或邮箱登录，调用 Xenix AI，查看积分明细并购买积分包。 | 在桌面客户端完成登录、调用、支付、履约与用量核对。 |
| 消费版的工作区留在设备上。 | 托管服务可用性与用户已完成的本地工作各自独立。 | 离线或退出后仍可打开会话、数据和成果，已安装 OCR 可继续处理本地工作。 | 离线、退出、恢复连接与隐私边界验收。 |
| User knowledge can guide data analysis with source-linked evidence. | Business rules and operating experience often live outside datasets. | A user can import a supported document once and the Agent can retrieve a bounded, citable passage while analyzing data. | Knowledge import, lookup-tool, citation, and Agent benchmark coverage. |
| Both desktop editions support English, Simplified Chinese, Traditional Chinese (Taiwan), and Japanese. | Business users should work in the configured interface language. | The selected language persists and also guides the conversation language for new work. | Locale persistence and UI-switch coverage. |
| Background work is visible and controllable in one place. | Users should be able to see and stop long-running work without leaving the app. | The Background tasks window lists ML and Knowledge work with a shared status, and a queued or running job can be cancelled. | Job-layer scheduling and background task coverage. |

## Capabilities and Workflows

消费版和企业版共用以下工作方式。打开应用进入新建分析页，还没有分析时进入「开始使用」。首次发送后出现会话标题和「数据与成果」入口。用户可以从侧栏查找、重新打开或整理分析。

- An analysis whose reply finishes or fails while it is not open shows an unread dot until the user opens it; the mark survives a restart.
- An analysis whose latest reply failed shows an error icon, which outranks the unread dot, until a later reply succeeds. A reply the user stopped is not a failure.
- An analysis that is still answering or has queued messages shows a working mark, which outranks both.
- A failed reply caused by a common provider condition (key rejected or revoked, usage exhausted, rate limit, missing model, unreachable or failing service, conversation too long) is explained in plain words with the next step; the raw provider text goes only to the log.
- 长会话需要压缩上下文时，当前会话的模型概括较早的消息，后续请求携带该摘要和近期消息。时间线保留全部原文并标记压缩位置。自部署版可在设置中填写各对话模型的上下文窗口，消费版由服务提供该值。

1. Start or reopen an analysis and attach a local CSV or Excel file, or select data already registered in the analysis scope. Selected inputs appear above the composer. Reusing a registered dataset keeps its original identity and provenance.
2. Ask Xenix to inspect, combine, clean, prepare, summarize, or visualize the
   registered data.
3. When useful, define data roles and train, tune, or apply a reusable analyzer.
4. 打开会话的[数据与成果](#数据与成果)栏，核对来源和解读，查看后台任务或打开原件。
5. 用户可以为下一轮回答选择模型，已发出的请求不受影响。企业版由用户配置模型和提供商凭据，消费版从 Xenix AI 提供的模型中选择。
6. Open the Knowledge Workspace, select or drop TXT, DOC/DOCX, PPT/PPTX, RTF, EPUB, ODT/ODP, PDF,
   JPEG, or PNG material, and let the Agent apply relevant saved knowledge through
   source-linked lookup.
7. Open About to review the installed Xenix version and manually check for
   software updates. A confirmed download reports percentage progress in a
   modeless window before the user explicitly chooses whether to restart and
   apply it.
8. Open Background tasks from the sidebar to review application-wide work, including knowledge import and index
   builds, model training, evaluation, and apply runs — and cancel a queued or
   running job. Knowledge work resumes after a restart; model training is not
   automatically resumed.

### 项目和会话

- 可从「新建分析」选择项目，或从项目直接开始分析。点击「项目」进入总览，点击项目名查看其会话、数据和成果，也可重新打开最近的分析。
- 查找同时匹配项目名和分析标题，支持方向键选择和 Esc 退出。缩小查找范围时，已选项仍然匹配就保留选择。
- 会话可以拖动排序，拖入「已置顶」即置顶，拖进项目即移入。置顶会话排在最前，手动排序保留，其余按创建时间从新到旧排列。回复和改名都不改变顺序。没有项目时，独立会话列在「对话」下，有项目后列在「无项目」下。
- 右键菜单始终提供「移动到项目」，也可在其中创建项目并直接移入。移出项目后会话恢复独立。移动保留草稿、历史输入和成果的访问权，已登记数据的归属不变，之后新发送的文件登记到目标项目。
- 项目的「数据」汇集登记在该项目下的数据和项目会话附加、生成或引用的数据。项目成果按生成该成果的会话当前所属项目汇总。

### 会话输入与语音

- 空闲时主操作为发送。回答进行中，草稿为空时可以停止，有草稿时可以排队追问或引导当前回答。默认排队，可在设置中切换。发送键和备用键默认分别为 Enter 和 Ctrl+Enter，回答进行中备用键执行另一种方式。
- 可从任意一条用户消息开始编辑并重发。若会移除后续记录，先请求确认。将消息复制到输入框时恢复正文和原有附件引用，供用户编辑后再发送。
- 语音只写入草稿，绝不自动发送。点击麦克风或按一下快捷键开始，再按一次结束，也可按住快捷键说话、松开结束。默认快捷键为 Ctrl+M，macOS 同样用 Control 键。录音中显示实时转写并锁定编辑，Esc 放弃此次录音、恢复原草稿。切换会话后，识别结果仍回到原会话。
- 可在设置中选择麦克风。未选择或所选设备断开时用系统默认设备。转写连接中断时继续录音，结束后重新识别整段。重试失败则将录音保留在内存中，供用户重试或放弃。
- 语音词典可在设置中编辑，也可从输入框右键菜单添加选中的词。每次识别都带上词典及附件、项目、数据和列的名称，按词典修正拉丁字母的大小写和空格。
- 语音输入只在桌面版提供。自部署版可选提供商和识别模型，消费版使用托管识别服务，两版都能编辑词典。

### 工作过程与消息导航

连续的工具调用组成一段工作过程。每步标题根据工具类型和执行状态选用预设文案，步骤数和失败数按实际记录统计。Agent 无需另写步骤说明，展示工作过程不额外调用模型。

用户可以展开每一步核对调用参数、结果或错误。连续多步全部成功后默认折叠，执行中、失败或取消时默认展开。用户手动选择的展开状态和阅读位置在回答更新及结束时保留。

消息大纲按时间顺序列出用户提问，标出当前问题和提问时间。选择问题可直接跳到原消息，包括尚未加载的历史。向上翻阅历史时，新内容到达不会把用户拉回底部。跳转按钮回到底部并恢复跟随最新内容，只有会话空闲且已在底部时才跳到最近一次提问的末尾。

### 数据与成果

在「数据与成果」中查看当前分析的成果、数据和任务。项目总览的右栏只显示项目数据和成果，侧栏的「后台任务」提供应用级总览。左右侧栏宽度可调整，收起右栏再打开时保留本窗口内的宽度。

成果列表默认显示本会话生成的成果，可筛选本会话引用的历史成果。详情列出已保存的解读、计算方法、预览、来源数据和原件。没有解读时省略该项，仍可查看已有的方法和限制。有多个文件时可选择原件。展开「执行记录与历史解读」可查执行参数、原始记录及过往解读。

同一范围内筛选成果或任务时，旧记录在等待期间仍可见但不可操作。切换会话或项目时立即移除上一范围的内容。

后台任务可查看状态、时间、失败原因和执行日志。选择「查看成果」可打开单项成果，或列出该任务的多项成果。成果也能回到对应任务，退出任务详情后恢复该范围的任务列表。

### 桌面命令与操作反馈

- macOS 原生应用菜单提供「关于」「检查更新」和「设置」，另有文件、编辑、窗口和帮助菜单。Windows 主窗口直接支持快捷键。打开设置用 `⌘+,`（macOS）或 `Ctrl+,`（Windows），查找用 `⌘+K` 或 `Ctrl+K`。
- 确认破坏性操作时默认选中取消，避免无意间按回车执行。
- 读取失败时保留仍然适用的内容，允许就地重试，依赖新数据的操作暂不可用。

## 开始使用

每次新建分析都提供四个起步建议。选择建议只把可编辑的提问填入输入框，用户确认发送后才开始分析。

我们的用户大多没有数据分析经验，也不该被假设会主动探索。是否进入「开始使用」只看这是不是第一个会话：还没有任何分析时，新建分析页照常显示欢迎语和推荐操作，输入框里预填一句示范提问，例如「我开了家餐馆，帮我看看哪些菜经常被一起点，适合做成套餐？」，每隔几秒以打字机效果换成下一句。
用户直接发送就能出发，这一条会话按引导方式进行；之后的新建分析都是普通会话，输入框为空。一旦打字、点击输入框、选推荐操作或发送，轮换立即停止，发出去的总是完整的一句；直接打字或用输入法输入会替换掉示范提问。
首发覆盖餐饮、零售电商和跨境电商。引导通过对话教会用户直接说出想要的成果，例如一份菜品套餐推荐或一份月度销售报表，而不是填写资料或点击功能导览。
引导会话列出成果需要的数据、每份数据的关键字段，并只针对用户在用的系统说明一般从哪里导出。用户手上没有数据时，Agent 现场生成明确标注为样例的数据来演示，样例不属于用户的业务记录。
Agent 先做再问：从用户的话里推断行业、目标和时间范围，一句话说明假设后直接给出成果，由用户事后纠正。只有任何合理假设都做不下去时才反问，而且一次只问一个短问题，并给出可点击的答案，不连环追问，不摆表单。
每轮回答都给出可直接点击的下一步，用户不必打字也能继续。引导会话和普通分析一样消耗积分，因此每轮都要产出用户看得到的东西，只提问或确认的一轮是浪费。
未登录也能打开「开始使用」和修改预填的提问。消费版在第一次发送时要求登录，登录成功后自动发出这条消息，继续同一段对话。

## 回答的说法与详略

用户多是餐饮、零售和网店的经营者，没有分析背景，也不爱读长文。回答像熟悉生意的顾问对老板说话：开头一两句给出结论、对生意的意义和关键数字，不复述问题，不讲操作过程。
回答使用用户自己的生意说法，不用统计、机器学习和数据库术语，也不直接搬原始列名；确有必要的概念当场换成大白话，用户先用了的术语可以沿用。
回答简短但不漏关键：凡是会改变用户决定或可能误导用户的发现、数字和局限（步骤失败或未完成、结果暂不能用、数字不能相加、数据太少、缺口削弱结论）都用一句大白话说明。
排版保持清爽：短段落，不用表情，长回答才用标题，只加粗最关键的几个数字，表格只用于多项多指标对比。结尾给出一个具体的下一步。
评估时用真实会话的同一份计算结果对比改动前后的回答，从用户角度检查好懂、开门见山、排版、忠实和下一步，忠实程度不得低于改动前。

## 桌面会话中的生成式回答

Windows 桌面默认启用交互式回答。用户可在设置的常规页关闭，后续生成和历史阅读均尊重这一选择。

业务用户可以在回答里核对差异、试算条件和澄清业务口径，把选定的条件带入后续分析，减少为了同一个决定反复描述上下文的负担。
Agent 根据当前问题组织文字、数据和可交互的内容，决定它们如何联动。简单问题可以只用文字回答，已有明确规则时直接采用，避免重复确认。
可交互的内容穿插在正文中，出现在讲到它的位置，像一篇图文并茂的说明，而不是正文之后再附一块控件。某一处内容无法显示时只影响那一处，其余正文和控件照常可用。

回答边写边显示：正文随模型输出逐段出现，写完的图表和控件随即出现在原位，还在写的位置显示渐变占位；回答写完后控件才可以操作。

控件是消息内容的一部分，重新打开的历史会话中同样直接显示并可以操作。

长会话打开时先显示最近几轮，向上滚动时提前补上更早的内容，正在阅读的位置保持不动。
还没有去处的链接（正在写的链接、尚未生成好的文件）以渐变闪光显示且点击无效，文件就绪后自动变成普通链接。

例如，用户可以先调节采购预算，查看采购组合和预计毛利的变化。如果用户转而关心某种商品缺货的影响，回答可以对比可替代的商品和收益损失。
试算应让用户分清原始结果、当前假设和相应变化。用户能看到下一步将采用的条件，决定是否提交。查看或调整试算不更改已交付的结果。
用户多半不想打字，分析结果或反问之后，回答提供几条一键回复，点一下即作为用户的下一条消息发出；其余情况用户直接在输入框里说。
下一步需要用户自己的数据时，一键回复可以带上附文件：点一下先选文件，文件导入完成后连同这句话一起发出；取消选择则什么也不发，用户已在输入框写了内容时只放入附件和这句话，由用户自己发送。
Agent 每次请求都知道用户本地的当天日期（只到日，不含时刻），「下个月」「上周」等说法按这个日期理解。
回答继续生成时应保留用户已经做出的选择。交互不可用时，仍能阅读结论、核对已交付的成果并用文字继续对话。

评估时要实际改变条件，核对界面显示、下一步采用的条件和业务结果是否一致，同时检查无需交互的任务是否仍能直接完成。

## 消费版规则与范围

- 首发使用手机号或邮箱验证码公开注册与登录，无需邀请码。新注册邮箱按运营设置的完整域名开放，已有邮箱身份仍能登录。开启设备绑定时，同一台设备只能注册、登录一个账号，换账号可请客服解绑。一个账号可用多台设备，解绑不重发赠额。同一账号可绑定多种已验证身份。钱包、订单和套餐权益随账号在不同设备的客户端间同步，工作区留在当前设备。
- 托管 AI 功能需要登录、网络和可用积分。会话中直接显示可用的模型名称，不加提供商前缀。连接由服务统一管理，用户无需选择提供商或填写密钥，客户端不提供推理强度调节。用于调用的对话内容经网关实时转发，Xenix 托管网关不留存内容。
- 积分按免费、购买和订阅来源发放，可设到期时间。余额反映当前可用额度，扣减优先使用最先到期的积分。余额大于零才可发起新的收费请求，已准入的请求按实际结算可扣成负数。后续入账先抵欠。用户可查看每批积分来源、到期数量与使用记录。默认显示两位小数，可在「我的积分」查看完整精度。悬停消息的 Token 统计可查看整个会话累计实扣，保留完整精度。
- 答案已经生成时直接显示。费用尚未确认时，用量明细显示「结算中」，用户无需重新生成。确认由平台发版导致服务中断且未完成时，补偿该次实际扣除的积分，明细保留原扣费与补偿。
- 侧栏底部账号项的右侧显示当前可用积分。登录、关闭账号窗口和每轮回答结束时刷新，读取失败时保留上次的数字。
- 新对话默认由 Xenix AI 起一个简短的名字。用户可在设置的「通用」页关闭，之后新对话以第一条消息命名。自动命名和语音转写各自计费，关闭自动命名后不产生新的命名请求。
- 首发在客户端购买积分包，使用微信支付扫码。商城显示积分数和价格。积分包的有效期在收款表单、购买条款和购买后的订单详情中展示，以该笔订单的商品报价为准。支付由后端确认后履约，订单页反映支付、发放与退款进度。如开放定期套餐，到期由用户手动续购，首发无自动扣款。
- 离线或退出后仍可打开本地工作区，也可运行无需托管 AI 的功能。系统在需要 OCR 时自动准备组件，通过后台任务呈现进度和失败，准备完成后可在本机离线运行 OCR。

### 回答体验与反馈

消费版默认开启回答分享，用户可在设置中关闭。登录及首次分析不另弹问卷。开启期间新提交的提问、回答正文与后续操作用于判断回答是否帮用户完成任务。关闭后停止关联，重新开启不补传之前的对话。
复制、改写、追问和查看过程都可能有多种原因。结合实际任务与后续结果判断，不能把某一个动作直接解释成好评或差评。采集范围见[桌面契约](../20-prd-tdd/consumer-desktop-boundary.md#回答体验分析)。

### 消费版模型选择

用户能快速选到自己常用的模型，也能在发送前比较相对价格。快捷列表优先显示个人最常用的三个模型，不足三个时按服务端推荐顺序补齐。目录少于三款时只列实际可选项。「更多」始终排在最后，打开完整列表，展示每款模型的图标和用途。两处都在模型名下用一至五枚硬币表示相对价格。选中前三名以外的模型后，输入框仍显示本次选择，排名变化不切换当前模型。

常用顺序按账号已成功完成的对话轮数降序排列。同一轮对同一模型的多次工具调用只算一次，自动命名、语音和未完成的请求不计。次数相同按服务端推荐顺序排列。

## Rules and Scope of the Self-Deployed Edition

- Xenix serves one local operator. Roles, tenancy, and concurrent-user coordination are out of scope.
- Xenix does not mutate or delete user-selected source files. Cleaning,
  preparation, and transformation create derived registered data.
- Dataset identities are inputs to later work. User-openable outputs are
  service-registered artifacts.
- Local services, SQLite state, and local canonical artifacts remain authoritative.
  SSH workers provide execution and cache capacity only.
- External LLM-provider APIs are adapters, not a Xenix-owned remote backend.
- AI settings manage provider connections and their chat, embedding, and speech recognition model lists. Conversation settings select chat models for the default response, title, and turn guard. Knowledge settings select an embedding model for text vectors.
- 首版提供一个全局知识库，导入后在本机保留所选源文件的副本和解析内容，检索结果可追溯到原文。自部署版从知识库手动安装本地 OCR，支持独立的 JPEG、PNG 图片和扫描版 PDF。首版不提供多知识库管理、视觉语言模型识别或 Markdown 导入。解析和检索约定见[知识库契约](../20-prd-tdd/knowledge-base-boundary.md)。
- Browser-first operation, an always-on Xenix server, and hosted product authority
  are out of scope.
- Trial builds may enforce a build-time expiry and direct the user to a purchase or
  licensed-download path. They do not provide online license activation.

## Business Language

- **Dataset**: registered tabular data available to Xenix analysis and model work.
- **Artifact**: a service-registered result that the user can open or preview.
- **AI provider**: a configured AI API connection exposing any of chat, embedding, and speech recognition models.
- **LLM model**: the provider model selected for a conversation's next assistant
  response.
- **Trained analyzer**: a reusable analysis or ML result that can be applied to
  compatible data; UI copy may call it a trained model.
- **ML worker**: local or SSH-backed execution capacity selected by Xenix services;
  it does not own product state or canonical outputs.
- **Knowledge Library**: the global collection of imported business knowledge that
  the Agent may search; it is distinct from conversation attachments and Datasets.
- **Knowledge Unit**: a bounded, source-located passage derived from the current
  canonical document and used as the atomic retrieval result.
- **消费账号**：用户在客户端访问积分、订单与权益的身份主体。登录身份是用户验证并绑定到该账号的邮箱、手机号或微信。
- **Xenix AI** 是消费版托管 AI 服务的名称，涵盖多种可选的对话模型。
- **AI 积分**：消费账号使用 Xenix AI 的计量额度。钱包显示可用额度、来源和到期情况，账本保留发放、消耗和收回记录。
- **积分包**：付款确认后发放一批购买积分的一次性商品。
- **定期套餐**：提供固定服务期内的订阅积分和权益的商品，可手动续购。
- **订单**：记录一次购买确定的价格和条款，以及支付、履约与退款进度。权益表示账号在有效期内可用的能力。
