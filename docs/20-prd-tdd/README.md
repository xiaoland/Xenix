# Product TDD

Product TDD owns only technical contracts that multiple units must share to
preserve authority, topology, or compatibility. Source, schemas, configuration,
and tests remain authoritative for fields, enums, tool inventories, limits,
libraries, and other mechanically enforceable facts.

## Authority and Topology

The stable dependency direction is:

```text
UI -> services -> adapters and persistence
```

- UI collects intent and renders service results. It does not define business
  state, construct storage paths, or bypass services to operate on persisted data.
- Services own workflow semantics, validation, orchestration, and the coordination
  of SQLite records with filesystem artifacts.
- `LLMConversationService` owns canonical Thread/Message state, provider-facing
  context and adapter interaction, and the LLM-owned AgentTool
  protocol/registry/validation/invocation. Agent Harness owns live intake/import,
  sampling coordination, Thread-pause requests, and snapshot-to-Chatbot-event
  projection. Data,
  artifact, and ML services retain their domain authority.
- Adapters own provider, filesystem, database, and ML execution mechanics without
  becoming product-state authorities.
- SSH workers provide execution and cache capacity. Successful remote work is
  finalized into local service-owned state and artifacts.

The [LLM conversation boundary](llm-conversation-boundary.md) owns its
cross-unit topology and sequence. Fine-grained lifecycle and projection
invariants belong in [Unit TDD](../30-unit-tdd/README.md). Runtime paths, setup,
migration, observability, and recovery belong in
[Deployment](../40-deployment/README.md).

消费版桌面通过 Xenix 托管后端访问账号、钱包和订单，后端统一控制网关准入。原生分析运行时继续持有本地工作区权威。授权范围见 [ADR 0010](adr/0010-hosted-consumer-commerce-and-gateway.md)。

## Contract Routes

| Contract | Dependent units | Failure if lost |
| --- | --- | --- |
| [成果追溯与 Agent 解读](audit-center-contract.md) | UI、Agent、Dataset/ML/Artifact 服务与存储 | 解释覆盖领域事实、来源被误归属或产出失去可审计性。 |
| [Storage ownership](storage-ownership.md) | Services, persistence, Agent, data, artifact, and ML | State and bytes acquire competing authorities or unsafe deletion behavior. |
| [Artifact links](artifact-links.md) | Producing services, Agent Harness, Chatbot UI, LinkRouter, and ArtifactService | Dataset ids, artifact ids, or local paths become interchangeable and unsafe. |
| [LLM conversation boundary](llm-conversation-boundary.md) | Chatbot UI, Agent Harness, LLMConversationService, providers, Tool implementations, and DatasetService | A reverse dependency, second writer, or persistent execution authority reappears. |
| [ML task lifecycle](ml-task-lifecycle.md) | Agent tools, ML services, persistence, workers, and UI | Task state, placement, finalization, and result ownership diverge. |
| [Knowledge Base boundary](knowledge-base-boundary.md) | Knowledge Workspace, import/OCR services, storage, ArtifactService, Agent tools, and packaging | Parsed content, search projections, citations, or paths acquire competing authority. |
| [Job feed contract](job-feed-contract.md) | Knowledge services, ML services, the Job Scheduler, storage, and the Job Center UI | Scheduling vocabulary, restart policy, or status meanings diverge across domains. |
| [消费版身份与认证会话](consumer-identity-sessions.md) | 桌面、账号后端、登录适配器、网关 | 绑定串号、会话失效语义分裂或重复创建账号。 |
| [消费版钱包与账本](consumer-wallet-ledger.md) | 钱包、网关、订单履约、桌面 | 到期与可用余额不一致，或重复发放、扣减和回收积分。 |
| [消费版商品、订单与支付](consumer-commerce-payments.md) | 交易后端、支付适配器、钱包、桌面 | 支付与履约分离后丢单、重复入账或错退。 |
| [消费版 AI 网关准入](consumer-ai-gateway.md) | 桌面模型适配器、网关、账号、钱包、上游模型 | 未经准入调用、流式计费不收敛或对话内容外泄。 |
| [消费版桌面客户端边界](consumer-desktop-boundary.md) | 桌面装配、共享工作台、账号、知识导入、后台任务、发布 | 登录阻断本地工作，非消费设置残留，或 OCR 装配失去可见状态。 |
| [Architecture decisions](adr/README.md) | Units affected by each accepted decision | Rationale and compatibility consequences are lost or silently rewritten. |

## Verification

Use the contract-specific source and test anchors named by each document. Run the
smallest focused checks that prove the affected boundary; use `pdm run test` when
the blast radius is repository-wide or uncertain.
