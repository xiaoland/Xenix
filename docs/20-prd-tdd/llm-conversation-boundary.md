# LLM Conversation Boundary

## Admission

Chatbot UI, Agent Harness, `LLMConversationService`, provider adapters, and
AgentTool implementations share one authority and ordering boundary. Losing it
can recreate a second conversation writer, make a UI event authoritative, or
couple the LLM boundary back to Harness/domain code.

This contract owns cross-unit topology and sequence. Source, schemas, and tests
own exact records, payload fields, methods, limits, and adapter mechanics.

## Dependency and Authority Topology

```mermaid
flowchart LR
    UI["Chatbot UI"]
    H["Agent Harness<br/>live coordination and projection"]
    C["LLMConversationService<br/>canonical state and LLM protocol"]
    DS["DatasetService<br/>materialization and source provenance"]
    DB[("Conversation SQLite")]
    P["Provider adapter"]
    L["External LLM"]
    I["Concrete AgentTool implementations"]
    D["Dataset / ML / Artifact domains"]

    UI --> H
    H --> C
    H --> DS
    C --> DB
    C --> P
    P --> L
    I -. "implements LLM-owned AgentTool interface;<br/>registered by composition" .-> C
    I --> D
```

The dotted line is dependency inversion, not a reverse LLM dependency: concrete
Tool implementations depend on the interface defined by the LLM boundary and
are registered at composition. `LLMConversationService` invokes registered
Tools through that interface; it does not import Harness or concrete/domain
Tool modules.

## Authority Rules

- `LLMConversationService` is the sole canonical Thread/Message writer. It
  owns the provider-facing transcript, pending/final Message lifecycle, and
  the `AgentTool` protocol, registry, definition visibility, and invocation.
- A production AgentTool's strict typed input model is the single call-contract
  authority. The provider-facing JSON Schema is a bounded portable projection
  of that model, never a separately maintained definition; invocation validates
  the admitted arguments into that model before calling its typed
  implementation. Cross-field rules remain model validation rather than
  provider-schema combinators.
- Registration and invocation depend on the typed Tool contract, while provider definitions are a derived display projection. Skill guidance history likewise controls context presentation only; reading a catalog resource by Skill name and path does not require a prior guidance read or a committed activation record.
- Agent Harness owns transient application coordination only: source import,
  the decision to sample, Thread-pause requests, and snapshot-to-Chatbot-event
  projection. It does not directly write or mutate canonical Messages, dispatch
  a Tool, or serialize provider history. Pending-message cancellation remains
  internal cleanup/abandonment, not the product meaning of Stop.
- Chatbot UI submits intent and renders Chatbot Events. It neither accesses a
  conversation repository nor infers protocol state from storage rows or raw
  Tool payloads.
- [工作过程](../10-prd/README.md#工作过程与消息导航)沿用工具调用和结果的事件投影。Agent Harness 将工具名、状态、参数和已有结果或错误投影到同一工具事件，桌面端负责本地化和折叠。展示文案不写回会话历史，也不作为后续模型输入。
- Desktop conversation coordination keeps a process-local input queue per Thread and dispatches one submission at a time. Ordinary submissions wait until the active Harness submission settles. Steering submissions are presented ahead of ordinary follow-ups and ask Harness to yield at its next complete exchange boundary. Queued messages stay outside the canonical transcript and can be removed or restored to the composer before dispatch.
- Stop suspends automatic dispatch and keeps queued messages available. Resuming the queue or submitting another message restarts dispatch. A history edit receives priority for confirmation and dispatch after the active submission settles.
- Expected failures from local UI commands such as opening a link use transient operation feedback outside the timeline. Internal exception presentation is owned by [Unit TDD](../30-unit-tdd/application-composition.md#error-reporting). A terminal Harness submission failure uses a dismissible notification outside the timeline that remains until the next submission or Thread selection, while failures already represented by Chatbot Events, including connection retries and Tool failures, remain visible in the conversation UI.
- Final Messages are durable. A pending sampling Message is the sole
  provisional canonical state. There is no persistent `Turn`, `Run`,
  `ConversationStore`, execution ledger, or automatic cross-process recovery.
- DatasetService stages the source files in order before the Conversation transaction. An accepted User Message and its new Dataset registrations commit together. A failed file, closure during preparation, or rejected edit leaves no partial import. Previously committed datasets remain reusable by ID.
- User-message editing replaces the target and removes the confirmed suffix in one Conversation transaction, then samples from the replacement. A changed suffix rejects the write and leaves history intact. Existing Dataset attachments can be retained by identity. Independently managed artifacts, datasets, and jobs follow their own lifecycle.
- Finalization atomically commits independent ToolCall/ToolResult Messages and
  an Assistant Message when the provider emitted one. A ToolResult directly
  identifies its ToolCall; neither Artifact nor observability becomes
  conversation provenance.
- Provider parsing preserves the requested wire Tool name without requiring it to appear in the advertised definitions. Conversation resolves that name through the full registry; invocation checks registration and typed arguments, independently of definition visibility. Unknown Tools and invalid arguments, including malformed JSON or a non-object root, become canonical failed ToolResults without losing the response's usage or blocking other valid calls in that response. Registered Tools with valid arguments may execute before their definitions have been activated.
- An undecodable Tool call retains its original argument text in canonical content and has no decoded argument payload. Invocation returns its parse failure, including the JSON error position when available, without executing the Tool. History replay sends the original argument text and its paired failed result so the model can correct the call through the ordinary Harness loop. Complete and streaming responses use the same argument parser; empty argument text is an invalid call, not an implicit empty object. Unusable response envelopes or missing call identities remain Provider errors.
- Skill reading and Tool activation are independent operations. Skill reading returns domain guidance and a resource index without changing business Tool visibility; Tool activation changes visibility without loading Skill content. Each is projected from its own successful canonical ToolCall arguments and paired terminal status, independently of whether its result was paged. The built-in `result.page` remains available in every tool scope and returns the requested page directly without repaging its envelope.
- Completed training and tuning Tools associate each retained model with its evaluation facts and public Artifact handles, so delivering an evaluation report does not require a second status query. Pending work remains discoverable through `model.task.query`, which returns related evaluation status and result summaries; full persisted diagnostics are available on explicit request.
- A ToolResult stores one bounded direct JSON value. Tabular Tools choose XTT
  before returning; known and normalized failures use the typed `ToolFailure`
  value. Provider adapters only encode that value for their wire protocol, and
  Chatbot projection only copies/renders it; neither owns a raw-result fallback
  or a second semantic result representation.
- A ToolResult whose serialized JSON exceeds the canonical 64 KiB payload bound is materialized
  once into a filesystem-backed paged store (`state/paged_results/`) and the
  boundary returns a bounded paged handle (`result_id`, `total_chars`, `page_size`,
  `offset`, first page, `has_more`) instead of truncating or failing. The generic
  `result.page` Tool reads later pages by character range. The store is a bounded
  replay surface, not a second semantic authority or conversation record; it is
  cleaned on Thread deletion and by age-based GC at startup.
- The inline and exchange budgets apply to the returned value or page handle, not to the complete result before paging. Large successful results remain available through the page store without a separate raw-result byte cap.
- DatasetService owns materialized data and original-source provenance. After a
  snapshot is loaded, Harness may derive an ephemeral source attachment for
  Chatbot display. That presentation is not canonical content, provider input,
  or a recovery record; a missing original source is a soft display result.
- The LLM boundary passes the staged ToolCall Message identity into Tool execution.
  A Dataset-producing Tool may persist that stable reference with DatasetService
  derivation evidence before the ToolCall is finalized. Harness later resolves the
  evidence by that reference and projects it into the matching Tool event; it does
  not parse ToolResult content or create a second result authority. Agent-authored
  explanations are annotations, not system-verified evidence.
- The session Dataset view composes canonical Dataset attachments, persisted derivations associated with ToolCall identities, and ML outputs associated with public task handles returned in canonical ToolResults. Result handles determine membership only; Dataset/ML records determine names, inputs, operations and generations. Imported and legacy ML datasets do not need synthetic derivation rows or a migration to appear.
- Thinking, activity, connection, and usage are Chatbot Events. Observability
  may retain bounded diagnostics/usage but never restores, repairs, or replays
  conversation or Tool state.

## Live Submission and Sampling Sequence

```mermaid
sequenceDiagram
    actor U as "User"
    participant UI as "Chatbot UI"
    participant H as "Agent Harness"
    participant DS as "DatasetService"
    participant C as "LLMConversationService"
    participant P as "Provider adapter / LLM"
    participant T as "LLM-owned Tool registry"
    participant I as "Registered Tool implementation"

    U->>UI: "submit text and optional source files"
    UI->>H: "submission intent"
    opt "source attachment"
        H->>DS: "prepare source files without publishing"
        DS-->>H: "provisional Dataset summaries and batch"
    end
    H->>C: "append immutable UserMessage with optional batch"
    opt "accepted message with new files"
        C->>DS: "register prepared batch in message transaction"
    end
    C-->>H: "canonical snapshot"

    loop "while Harness elects to sample the final frontier"
        H->>C: "begin sampling"
        C-->>H: "pending Message identity"
        H-->>UI: "Thinking Chatbot Event"
        C->>P: "serialize history and sample"
        P-->>C: "normalized Assistant / ToolCall candidate"
        alt "Tool Calls proposed"
            C->>T: "validate and invoke registered Tool"
            T->>I: "execute through LLM-owned interface"
            I-->>T: "bounded outcome"
            T-->>C: "terminal ToolResult"
            C->>C: "atomically finalize ToolCall/ToolResult and Assistant when present"
        else "terminal Assistant"
            C->>C: "finalize Assistant"
        end
        C-->>H: "final snapshot"
        H-->>UI: "project snapshot to Chatbot Events"
    end
```

The pending Message gives Harness a stable identity for Thinking and internal
cleanup without making either a canonical conversation concept. When a
ToolResult leaves the final frontier requiring another LLM sample, Harness
chooses the next loop iteration; Tool invocation itself remains inside the LLM
boundary.

## Thread Pause Sequence

```mermaid
sequenceDiagram
    actor U as "User"
    participant UI as "Chatbot UI"
    participant H as "Agent Harness"
    participant C as "LLMConversationService"
    participant P as "Provider adapter / LLM"
    participant T as "Registered Tool"

    U->>UI: "Stop"
    UI->>H: "pause_thread(thread_id)"
    H->>C: "pause_thread(thread_id)"
    Note over C: "process-local admission gate"
    alt "provider request has not been admitted"
        C-->>H: "discard provisional Message; stable snapshot"
    else "provider I/O is already in flight"
        P-->>C: "response may arrive"
        C->>C: "discard post-pause response"
    else "an admitted Tool exchange is executing"
        T-->>C: "complete its atomic result set"
        C-->>H: "final ToolResult snapshot"
    end
    Note over H,C: "no later provider request for this Thread"
    U->>UI: "new explicit UserMessage"
    UI->>H: "submission"
    H->>C: "append UserMessage"
    Note over C: "clear runtime pause; do not replay stale ToolResult"
```

Pause linearizes with each provider-attempt admission inside
`LLMConversationService`. Once an already admitted Tool-calling exchange has
started execution, it may settle its complete atomic result set rather than
splitting a durable ToolCall/ToolResult group; pause still prohibits its next
provider admission. Pause is runtime-only: it is not a durable Turn, Run, or
recovery record, and process restart does not restore it. A new explicit
UserMessage is the only resume command after a paused terminal ToolResult; it
never causes automatic replay of that old frontier.

Submission admission uses a process-local claim per Thread from preparation through terminal sampling. An explicit new submission can append to an idle Thread after a failed request, a Stop, or process restart, even if the last durable Message is a UserMessage or ToolResult. Existing final Messages remain in the transcript, completed Tool exchanges are replayed as history, and sampling starts from the new UserMessage. Pending sampling, duplicate submission identities, and stale frontier checks remain independent of the final Message kind.

When the desktop queue requests steering, Harness yields before the next provider request. A complete assistant response is committed. A proposed tool batch can be abandoned before its first invocation, while a started batch commits its complete ToolCall/ToolResult set before yielding. The desktop then dispatches the steering message as the next explicit UserMessage.

## History Reopen and Source-Presentation Sequence

```mermaid
sequenceDiagram
    actor U as "User"
    participant UI as "Chatbot UI"
    participant H as "Agent Harness"
    participant C as "LLMConversationService"
    participant DB as "Conversation SQLite"
    participant DS as "DatasetService"

    U->>UI: "open retained Thread"
    UI->>H: "request Thread view"
    H->>C: "get canonical snapshot"
    C->>DB: "load Thread and Messages"
    DB-->>C: "read snapshot"
    C-->>H: "snapshot"
    H->>H: "pure structural Chatbot projection"
    loop "each canonical DatasetBlock"
        H->>DS: "resolve source presentation by dataset_id"
        DS-->>H: "bounded metadata, openability, or no result"
    end
    H-->>UI: "enriched Chatbot Events"
```

The UI opening target is a short-lived desktop capability, not ordinary event
content. A missing/malformed source therefore cannot prevent the snapshot from
opening or cause provider/canonical data to gain a local path.

Copy resolves original source paths through Dataset provenance for the explicit clipboard action. The desktop writes a versioned Xenix draft payload alongside plain text. Pasting restores the draft and passes paths through normal attachment validation before any import.

The same post-snapshot seam may attach Dataset derivation evidence to a Tool event
by its ToolCall identity. Unlike source presentation, this evidence is persisted
Dataset authority; the Chatbot block remains only its read-only UI projection.

## Safety and Change Rules

- Application/runtime Thread deletion goes through `LLMConversationService`.
  It rejects deletion while a submission is active or sampling is pending. Its storage path deletes
  dependent ToolResults before their ToolCalls and remaining Messages.
- Changes to a provider, Tool, pending lifecycle, source presentation, or
  Chatbot event must preserve the topology above. Do not add a convenience
  callback from LLM to Harness or a second state holder for presentation or
  execution recovery.
- Stop may not be reimplemented as cancellation keyed by a provisional pending
  Message. A Tool already executing is not promised cancellation, rollback,
  idempotency, or domain-side-effect compensation; the pause only closes later
  LLM admission for its Thread.
- The boundary intentionally accepts process loss of an incomplete exchange
  and possible domain side-effect orphans. A later user-driven sample may
  repeat semantic work; it must not infer a ToolResult from logs, Artifacts, or
  domain rows.

## Verification Routes

- Harness coordination, Tool sequencing, direct ToolResult/XTT continuity, and
  the command/snapshot boundary: `tests/agent/test_agent_harness_first_slice.py`.
- Skill reading, independent Tool activation and history reload: `tests/agent/test_agent_harness_first_slice.py`.
- ToolResult paging: `tests/llm/test_tool_result_pagination.py`.
- Chatbot projection of Dataset audit evidence: `tests/ui/test_chatbot_contract.py`.
- Knowledge retrieval and the lookup Tool:
  `tests/knowledge/test_knowledge_retrieval.py` and
  `tests/knowledge/test_knowledge_lookup_tool.py`.
- Canonical storage, deletion ordering, and migration/bootstrap:
  `tests/storage/test_migrations.py`,
  `tests/storage/test_storage_bootstrap.py`, and
  `tests/storage/test_storage_artifacts.py`.
- End-to-end Agent behavior (live, paid): `tests/e2e/agent_harness/`.
