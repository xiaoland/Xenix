# Agent Harness Benchmark

Applies to live cases, synthetic fixtures, and `_infra/` in this subtree. Production behavior remains owned by production services.

- Before changing cases, judging, budgets, or reports, read the [benchmark unit design](../../../docs/30-unit-tdd/agent-harness-benchmark.md).
- Prompts describe business goals and constraints, not Tool sequences or parameter recipes. Oracles verify public outcomes rather than secretly restoring removed procedural requirements.
- For discovery scenarios, preserve the user's uncertainty. Keep expectations in the oracle and omit indirect cues such as “我想自己点着看看” from the prompt. A case that explicitly requests controls tests fulfillment. Keep the original result even if no controls appear. See [demo input guidance](../../../scripts/ui_lab/AGENTS.md).
- Keep normal tests offline. Live acceptance uses explicitly supplied Subject, optional Embedding, and optional Judge settings.
- Do not add automated tests of benchmark infrastructure. `pdm run benchmark-agent-harness -- --collect-only -q` verifies discovery without provider calls; use saved evidence or explicit live runs for outcome checks. Shared contributor guidance owns broader verification.
