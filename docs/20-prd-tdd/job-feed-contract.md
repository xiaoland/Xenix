# Job Feed Contract

## Admission

Knowledge services, ML services, persistence, the Job Scheduler, and the Job Center UI all depend on one scheduling vocabulary and one authority split. Losing it lets a second writer, a divergent status meaning, or a competing restart policy make the Jobs window disagree with the underlying domain work.

This contract governs the unified background-work feed. It does not restate the [ML task lifecycle](ml-task-lifecycle.md) or the [Knowledge Base boundary](knowledge-base-boundary.md); those owners remain the authority for their own domain rows.

## Identity and Authority

- `JobRow` owns the unified scheduling record: a `(domain, reference)` pair is unique, where `domain` is `knowledge` or `ml` and `reference` is the domain's own stable identity.
- The scheduler owns queueing, dispatch, concurrency, and `JobRow.status`. A domain handler owns its domain row lifecycle and reports completion with a terminal `JobOutcome`.
- Routing uses `(domain, kind)`. Knowledge import, content preparation, and index build have distinct handlers; the ML handler owns all kinds in its domain. Register the full graph before starting the scheduler; overlapping or late registrations are rejected instead of replacing an owner.
- `enqueue` is idempotent: re-registering the same `(domain, reference)` returns the existing `JobRow` instead of creating a duplicate.
- The job feed (`JobQueryService`) is read-only. Lifecycle authority deliberately remains with the originating Knowledge or ML service.

Exact fields, enums, the table shape, and the backfill edge are owned by source, schemas, and the migration tests.

## Lifecycle

The shared semantic progression is:

```text
queued -> running -> succeeded | failed | cancelled
queued -> cancelled
```

- Dispatch claims queued rows first-in, first-out by `(created_at, id)` and marks them running with `started_at`.
- Returning `JobDependency` releases the execution slot while the job stays running. After the same-domain prerequisite reaches any terminal state, the scheduler calls the handler again. The handler interprets the prerequisite’s result.
- During shutdown a handler may raise `JobInterrupted` to leave the running job for domain recovery. Other handler exceptions become `failed` with an `error_summary`.
- Concurrency is per domain. Knowledge work is serial (each Knowledge handler declares a limit of one); ML work uses the ML service's configured concurrent-task limit.
- If a handler cannot read its concurrency limit, work for that domain stays queued while other domains continue to dispatch. The scheduler retries the capacity read after a delay even when no new work arrives.
- ML dispatch takes the update coordinator's activity lease before claiming the scheduling row and releases it after recording the outcome. During an update handoff, an armed ML job stays queued and can run when the handoff is cancelled. Successful handoff and process exit follow the ML restart policy below. Knowledge dispatch follows its own replay policy.
- A temporary SQLite write lock delays recording a completed job. The worker retries the outcome write while the scheduler is running and retains the ML activity lease throughout. An unrecoverable storage failure or shutdown during contention leaves a diagnostic in the application log.
- Different kinds share the domain budget and FIFO ordering. If handlers declare different limits for the same domain, the smallest limit applies. Arming and cancellation use `(domain, reference)`, so references in unrelated domains cannot suppress each other's work. Unarmed historical ML jobs do not sit in front of newly admitted work.

## Restart and Recovery

Restart semantics are domain-specific, not a global rule:

- **Knowledge** replays: a handler's `recover` resets its persisted running rows to queued and materializes a fresh `JobRow` for any domain unit that surfaced during recovery, so queued and running Knowledge work survives an application restart.
- If Knowledge recovery explicitly identifies pending domain work whose existing scheduling row is terminal (for example after an earlier routing failure), reuse that row and reset its scheduling outcome before replay. Domain recovery is the authority to replay; terminal rows are not independently resubmitted by the scheduler.
- **ML** is a permanent orphan: queued and running ML jobs are never auto-requeued or redispatched after a restart. They retain their persisted status for observation and require an explicit new domain request; startup is not permission to resume them.

## Cancellation

- The scheduler checks the owning handler's `can_cancel` capability before changing the job or signalling its handler. A rejected request returns false and the job continues its existing lifecycle.
- The scheduler marks an accepted queued cancellation as `cancelled` and calls the handler to cancel the domain work.
- Cancellation and dispatch claim are serialized, and cancelling a terminal job has no effect.
- A running job is delegated to its handler's `request_cancel`; the domain decides how to stop the work and the scheduler records the terminal outcome it reports.
- Handlers advertise supported management actions via `JobCapabilities`; the feed and UI render only those actions.

## Feed Projection

The feed maps each domain's own status vocabulary into the shared `JobStatus` vocabulary and fails loudly on an unrecognized status rather than misclassifying it.

- Knowledge: `pending`/`queued` -> queued; `running` -> running; `failed`/`needs_attention` -> failed; `cancelled` -> cancelled; `succeeded`/`canonical_ready`/`retrieval_ready`/`reused` -> succeeded.
- ML: `pending` -> queued; `running`/`succeeded`/`failed`/`cancelled` pass through unchanged.

The feed presents `knowledge:<reference>` and `ml:<id>` as stable presentation ids while keeping the domain's raw identity separately for management actions.

Service, status, and case-insensitive text filters combine before the display limit is applied; older matching tasks must not disappear behind an unfiltered recent-task cutoff. The UI compares stable status values across Qt's string conversion, preserves selected filters on language changes, and offers another page only when an additional matching task exists.

## Verification

Scheduling and recovery behavior is covered by `tests/runtime/test_job_scheduler.py` and `tests/runtime/test_job_service.py`; Knowledge dispatch by `tests/knowledge/test_knowledge_job_handlers.py`; the Job Center feed projection by `tests/ui/test_job_center.py`. Persistence and backfill are covered by the migration tests under `tests/storage/`.

## 会话范围与执行详情

JobQueryService 用 JobScope 区分无选中会话、指定会话和所有会话，先限定范围，再按状态和文本筛选并分页。当前会话只包含直接发起的任务及继承来源的自动评估，无当前会话时为空，全局 Knowledge 任务仅在所有会话中显示。
JobCenterView 在工作台检查栏显示任务记录与日志，通过任务身份打开成果详情或该任务的成果列表。会话范围、成果可用性和导航见[成果追溯契约](audit-center-contract.md)。
