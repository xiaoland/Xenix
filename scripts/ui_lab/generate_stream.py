"""Run the desktop Agent on a selected development submission, recording public stream events."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.observability import LocalLLMUsageObservability
from xenix.services.agent.composition import build_headless_agent_services
from xenix.services.agent.contracts import SubmitUserTurnInput
from xenix.services.agent.source_attachments import SourceAttachmentInput
from xenix.services.embedding_service import EmbeddingSettingsService
from xenix.services.llm import FrozenLLMSettingsSource, LLMProviderConfig, LLMService, LLMSettings
from xenix.services.ml.worker_settings import MLWorkerSettingsService
from xenix.services.storage import StorageBootstrapService

from .stream_case import ATTACHMENT, CASE, CHAT, MODEL, generation_key


def generate(home: Path, output: Path) -> None:
    os.environ["XENIX_APP_HOME"] = str(home)
    paths = ensure_app_dirs(get_app_paths(home=home))
    provider = LLMProviderConfig(
        key="bailian",
        base_url=os.environ["BAILIAN_BASE_URL"],
        api_key=os.environ["BAILIAN_API_KEY"],
        models=[MODEL],
        streaming_enabled=True,
    )
    settings = LLMSettings(providers=[provider])
    usage = paths.logs / "usage.jsonl"
    storage = StorageBootstrapService().initialize(paths)
    services = build_headless_agent_services(
        paths=paths,
        session_factory=storage.session_factory,
        llm=LLMService(FrozenLLMSettingsSource(settings)),
        embedding_settings_service=EmbeddingSettingsService(paths),
        ml_worker_settings=MLWorkerSettingsService(paths),
        usage_observability=LocalLLMUsageObservability(usage),
    )
    services.scheduler.start()
    try:
        harness = services.harness
        thread = harness.create_thread(title=CASE["title"], interface_locale="zh_CN").thread
        turns = []
        for index, text in enumerate([CASE["text"], CASE["demoFollowUp"]]):
            submission = SubmitUserTurnInput(
                thread_id=thread.id,
                text=text,
                interface_locale="zh_CN",
                source_attachments=[] if index else [SourceAttachmentInput(file_path=str(ATTACHMENT.resolve()))],
            )
            started = monotonic()
            final = None
            previews = []
            print(f"Turn {index + 1}, {MODEL}, {text}", flush=True)
            for event in harness.submit_user_turn_stream(submission):
                if event.kind == "activity" and event.chatbot_event.text:
                    previews.append((round((monotonic() - started) * 1000), event.chatbot_event))
                elif event.kind == "snapshot":
                    if event.is_final:
                        final = event.chatbot_events
                    else:
                        previews.clear()
            if not final:
                raise RuntimeError("No final snapshot")
            start = max(i for i, e in enumerate(final) if e.author == "user")
            response = next(e for e in reversed(final[start + 1 :]) if e.kind == "text" and e.author == "assistant")
            answer = response.text or ""
            print(
                f"{len(previews)} previews, {len(answer)} chars, GenUI={bool(response.interactive_answer)}", flush=True
            )
            # Keep exact emitted prefixes, including revisions, without duplicating the whole answer per token.
            stream = [
                [ms, len(prefix) if answer.startswith(prefix) else prefix]
                for ms, e in previews
                if (prefix := e.text) is not None
            ]
            turns.append(
                dict(
                    input=text,
                    source="demoFollowUp" if index else "development",
                    answer=answer,
                    interactive=bool(response.interactive_answer and response.interactive_answer.source),
                    stream=stream,
                    preview=previews[-1][1].model_dump(mode="json", exclude_none=True, exclude={"text"})
                    if previews
                    else None,
                    tools=[e.tool_name for e in final[start + 1 :] if e.kind == "tool"],
                    request=final[start].model_dump(mode="json", exclude_none=True) if index else None,
                    responseId=response.id,
                    messageIds=response.source_message_ids,
                )
            )
        counts = [json.loads(s) for s in usage.read_text().splitlines()] if usage.exists() else []
        tokens = {key: sum(r[key] for r in counts) for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
        print(f"Provider usage: {tokens}", flush=True)
        result = dict(
            revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            run=os.environ.get("GITHUB_RUN_ID"),
            model=MODEL,
            label=CHAT["label"],
            generationKey=generation_key(),
            attachmentSha256=hashlib.sha256(ATTACHMENT.read_bytes()).hexdigest(),
            tokens=tokens,
            case=CASE,
            turns=turns,
        )
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        if len(stream) < 2:
            raise RuntimeError("Missing visible streaming previews")
    finally:
        services.scheduler.shutdown()
        storage.engine.dispose()


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        generate(Path(temp), Path(sys.argv[1]))
