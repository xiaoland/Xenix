# Observability

## When to Use

Developers and support operators use this runbook to inspect local logs, enable or verify OTLP export, or keep a failing telemetry backend from affecting the desktop application. Observability failure must not make interactive startup depend on backend availability.

Agent submissions emit an `agent.harness.submit_user_turn` span across the full
stream lifetime. It carries the OpenTelemetry GenAI operation, requested model,
conversation correlation, and attachment counts; exceptions are recorded by the
shared span boundary. Agent Harness benchmark reports use the same operation and
conversation attribute vocabulary, allowing a benchmark failure to be compared
with production traces without coupling benchmark code to an exporter.

## Local Evidence

Xenix writes JSON Lines to `logs/xenix.log` under the active runtime home. The file rotates at approximately 1 MB and retains three backups. Logs may contain local paths and diagnostic context; handle them as sensitive support evidence.

LLM token usage has a separate `logs/llm-usage.jsonl` journal with the same
bounded rotation. It contains only normalized token counts plus hashed
correlation keys, so the UI can reproject a retained usage overview after a
Thread is reopened. It contains no prompt, raw provider payload, raw Thread or
Message id, Tool Result, or replay state. Missing or rotated journal data hides
that overview only; it must never repair conversation state, Tool execution, or
provider history.

When OTLP metrics are enabled, the same normalized usage counts may also leave
the device as metrics, tagged with operation and a hashed model key. They still
contain no prompt, raw provider payload, Thread/Message id, or Tool Result, but
their retention and access control are owned by the configured telemetry backend.

`config/telemetry.json` stores a randomly generated persistent install id. It is not derived from machine identity, but it correlates activity across runs and therefore remains sensitive.

## UI layout evidence

For source diagnosis, `XENIX_LAYOUT_DEBUG=true` schedules a structured Qt UI
snapshot after the main layout settles and writes it to the application log. The
snapshot contains separate QObject-ownership and real `QLayout.itemAt()` trees,
geometry, size policy, visibility/focus state, semantic identifiers, and render
structure. Runtime capture omits widget text, combo text, message bodies, and
field values; it never takes a screenshot. The structured tree retains semantic
identifiers and per-item references, and for file-attachment chips those
references are resolved source paths, so the tree is not path-redacted.

The bounded `qt.log` also preserves local paths and diagnostic text after credentials. Credential values following API-key, authorization, or Bearer markers are redacted individually rather than discarding the rest of a log line.

Direct tests can explicitly register a synthetic root with the scoped
`ui_artifacts` fixture. A call failure writes `manifest.json`, `tree.json`,
`actual.png`, bounded/redacted `qt.log`, and `index.json` below
`ui-artifacts/<test-id>/`. Passing tests leave no artifact. A fixture-teardown
failure publishes the snapshot staged before pytest-qt closes its widgets. The
fixture never scans all top-level windows, the pytest temp tree, a runtime home,
or an unregistered application window.

Treat even synthetic screenshots as reviewable evidence. Do not register a root
backed by real user configuration or conversation content, and do not manually
add line-edit values, combo text, file paths, credentials, or message bodies to
the schema. Runtime/user screenshots require separate explicit authority and are
not enabled by the layout-debug switch.

Native CI captures every admitted Widget Lab scenario under
`ui-artifacts/scenarios/` via `pdm run ui-capture-all`, runs the native-window
smoke in a separate `windows` QPA pytest process, and rebuilds
`ui-artifacts/index.json`. The index contains only manifest metadata, relative
artifact paths, render identity, geometry, and file sizes; it does not add widget
text or user values. GitHub uploads only this allowlisted directory with
`if: always()` and retains it for 14 days.

The scenario images are capture-only evidence. No expected image or pixel diff
is authoritative yet. Promote a baseline only after repeated Native CI runs have
the same Windows runner, Python/PySide/Qt, Fusion style, Segoe UI font, locale,
DPI/DPR, and viewport identity and a reviewer has accepted the state. At that
point the baseline-update and comparison command must be added explicitly; do
not copy a local image into source and silently make it blocking.

## OTLP Enablement

Consumer distribution builds use the selected API origin plus `/telemetry` for OTLP/HTTP protobuf. Packaging discards ambient exporter settings and credentials. Only the `xenix.telemetry` logger exports application events, alongside traces and metrics. The Windows consumer launcher uses the same defaults unless an endpoint is set. See the [consumer runbook](../../infra/consumer/README.md#排障与运营) for dashboards, trace lookup, and monitoring health.

For other builds, standard OpenTelemetry endpoint, protocol, and header variables configure transport. Signal-specific values take precedence over global values. Source runs read them from the developer process. Formal packaging reads them once and embeds them in the frozen release configuration; an installed client ignores ambient `XENIX_OTEL_*`, `OTEL_SDK_DISABLED`, and `OTEL_EXPORTER_*` values.

- Traces and metrics enable when their signal endpoint is set, or when the global OTLP endpoint is set, unless their `XENIX_OTEL_EXPORT_*` override disables them.
- Remote log export is off by default. It requires both `XENIX_OTEL_EXPORT_LOGS=true` and a log or global endpoint.
- `OTEL_SDK_DISABLED=true` disables the SDK path.

Prefer signal-specific endpoints and headers when backends or credentials differ. Remote log export deserves separate review because it can transmit application diagnostic detail. Every embedded header/token is extractable from the client and must not be treated as a server-side secret.

## Verify and Degrade

After enabling a signal, perform one identifiable application action and confirm its arrival in the configured backend. If nothing arrives, inspect the local log and process output for exporter, protocol, authentication, DNS, or connection failures. Xenix has no built-in telemetry health screen, so backend receipt plus local failure evidence is the health check.

Interactive startup uses batch processing and does not synchronously flush after showing the main window. A slow or unreachable backend should not block Qt input; process-exit smoke and diagnostics may flush for deterministic evidence.

For source diagnosis, disable a signal with its Xenix override or remove its endpoint and restart. For an installed release, change the protected release build configuration and publish a new version; changing the user's process environment is intentionally not a supported remote reconfiguration path. Disable remote logs independently before traces or metrics, confirm normal interaction, confirm exporter failures stop, and verify intended remaining signals still arrive.
