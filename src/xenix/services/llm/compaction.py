"""Keep a long conversation within the model's window by summarising its older part.

Canonical Messages never change. A compaction record only changes what the next
provider requests carry: system prompt, contextual instructions, one summary,
then every Message from ``first_kept_message_id`` on, verbatim. The record stays
fixed until the next compaction so the request prefix remains cacheable.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from ..storage.models import (
    ConversationCompactionRow,
    ConversationMessageKind,
    ConversationMessageRow,
)
from .messages import DatasetBlock, SourceAttachmentBlock, blocks_from_payload, blocks_to_markdown
from .providers import ProviderMessage


_MAX_SUMMARY_TOKENS = 8_000
_MAX_KEPT_TOKENS = 24_000

# Occupancy comes from the usage providers report. Sizes of individual Messages are reported by nobody, so
# choosing what to keep and fitting the summary request estimate them. Two bytes per token errs towards
# overestimating Latin text, CJK and JSON alike, which keeps the summary input inside the window.
_BYTES_PER_TOKEN = 2
_MAX_TEXT_CHARS = 8_000
_MAX_ARGUMENTS_CHARS = 1_000
_MAX_RESULT_CHARS = 2_000


def summary_reserve(window: int) -> int:
    """Room kept free for the summary, and the output limit of the request that writes it."""
    return min(_MAX_SUMMARY_TOKENS, window // 8)


def compaction_trigger(window: int) -> int:
    return min(window * 9 // 10, window - summary_reserve(window))


def reported_occupancy(
    rows: list[ConversationMessageRow], compactions: Sequence[ConversationCompactionRow]
) -> int | None:
    """Input plus output tokens of the latest response. A summary outdates every response before it."""
    marker = _index_of(rows, compactions[-1].marker_message_id) if compactions else None
    recent = rows if marker is None else rows[marker + 1 :]
    return next((row.context_tokens for row in reversed(recent) if row.context_tokens), None)


SUMMARY_SYSTEM_PROMPT = (
    "You write a working summary of a data analysis conversation so the same assistant can continue it. "
    "Keep the user's goals and preferences, decisions made and their reasons, data sources with their dataset "
    "names, IDs and file names, results and links that were produced, key numbers, work completed, "
    "what remains to be done and open questions. "
    "Write concise notes in the language the user writes in."
)
_SUMMARY_REQUEST = "Summarise the conversation below."
_SUMMARY_HEADER = "Summary of the earlier part of this conversation:"

_USER_KINDS = (ConversationMessageKind.USER, ConversationMessageKind.CLIENT_CONTROL)
_MODEL_KINDS = (ConversationMessageKind.ASSISTANT, ConversationMessageKind.TOOL_CALL)
# Gateways word an oversized prompt differently; max_tokens alone is a parameter error, not this.
_CONTEXT_WORDS = ("context length", "context_length", "maximum context", "context window", "too many tokens")


def is_context_length_error(exc: BaseException) -> bool:
    code = getattr(exc, "error_code", None)
    if code in {"request_too_large", "llm_provider_http_413"}:
        return True
    return code == "llm_provider_http_400" and any(word in str(exc).lower() for word in _CONTEXT_WORDS)


def _tokens(value: str) -> int:
    return len(value.encode("utf-8", errors="replace")) // _BYTES_PER_TOKEN


def _row_text(row: ConversationMessageRow, *, bounded: bool) -> str:
    def clip(value: str, limit: int) -> str:
        return value[:limit] + " [...]" if bounded and len(value) > limit else value

    def dump(value: object) -> str:
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)

    if row.kind in _USER_KINDS:
        return "User: " + clip(blocks_to_markdown(blocks_from_payload(row.content_payload)), _MAX_TEXT_CHARS)
    if row.kind is ConversationMessageKind.ASSISTANT:
        text = row.text or row.refusal or blocks_to_markdown(blocks_from_payload(row.content_payload))
        reasoning = "" if bounded else row.reasoning or ""
        return "Assistant: " + clip(text, _MAX_TEXT_CHARS) + reasoning
    if row.kind is ConversationMessageKind.TOOL_CALL:
        return f"Tool call {row.tool_id}: " + clip(dump(row.arguments_payload or {}), _MAX_ARGUMENTS_CHARS)
    if row.kind is ConversationMessageKind.TOOL_RESULT:
        return "Tool result: " + clip(dump(row.value_payload or row.error_summary), _MAX_RESULT_CHARS)
    return ""


def _is_boundary(rows: list[ConversationMessageRow], index: int) -> bool:
    """A kept tail may open a user message or a whole model exchange, never split calls from results."""
    kind = rows[index].kind
    if kind in _USER_KINDS:
        return True
    return kind in _MODEL_KINDS and rows[index - 1].kind not in _MODEL_KINDS


def _index_of(rows: list[ConversationMessageRow], message_id: int) -> int | None:
    return next((index for index, row in enumerate(rows) if row.id == message_id), None)


def _pinned_user(rows: list[ConversationMessageRow], start: int, marker: int) -> ConversationMessageRow | None:
    """The latest user message at compaction time stays verbatim even when the cut passed it."""
    if any(row.kind is ConversationMessageKind.USER for row in rows[start : marker + 1]):
        return None
    return next((row for row in reversed(rows[:start]) if row.kind is ConversationMessageKind.USER), None)


@dataclass(frozen=True)
class CompactedHistory:
    summary: ProviderMessage | None
    rows: list[ConversationMessageRow]


def compacted_history(
    rows: list[ConversationMessageRow], compactions: Sequence[ConversationCompactionRow]
) -> CompactedHistory:
    """Apply the newest compaction to the finalized Messages."""
    record = compactions[-1] if compactions else None
    start = _index_of(rows, record.first_kept_message_id) if record is not None else None
    if record is None or start is None:
        return CompactedHistory(None, rows)
    marker = _index_of(rows, record.marker_message_id)
    pinned = _pinned_user(rows, start, len(rows) - 1 if marker is None else marker)
    content = f"{_SUMMARY_HEADER}\n{record.summary}"
    attached = dict.fromkeys(
        block.to_markdown()
        for row in rows[:start]
        for block in blocks_from_payload(row.content_payload)
        if isinstance(block, (DatasetBlock, SourceAttachmentBlock))
    )
    if attached:
        content += "\n\nData attached earlier:\n" + "\n".join(f"- {line}" for line in attached)
    kept = rows[start:] if pinned is None else [pinned, *rows[start:]]
    return CompactedHistory(ProviderMessage(role="user", content=content), kept)


@dataclass(frozen=True)
class CompactionPlan:
    first_kept_message_id: int
    marker_message_id: int
    request: list[ProviderMessage]


def plan_compaction(
    rows: list[ConversationMessageRow],
    compactions: Sequence[ConversationCompactionRow],
    *,
    window: int,
    rejected: bool = False,
) -> CompactionPlan | None:
    """Choose what to fold into the next summary, or None when too little would be gained.

    `rejected` follows a context-length rejection: the real window is smaller than assumed, so much less
    is kept and the summary request gets at most half of what it folds.
    """
    previous = compactions[-1] if compactions else None
    covered = _index_of(rows, previous.first_kept_message_id) if previous is not None else None
    if covered is None:
        previous, covered = None, 0
    boundaries = [index for index in range(covered + 1, len(rows)) if _is_boundary(rows, index)]
    if not boundaries:
        return None
    suffix = [0] * (len(rows) + 1)
    for index in range(len(rows) - 1, -1, -1):
        suffix[index] = suffix[index + 1] + _tokens(_row_text(rows[index], bounded=False))
    keep_tokens = min(_MAX_KEPT_TOKENS, window // 4)
    minimum_tokens = keep_tokens // 4
    input_tokens = window - summary_reserve(window)
    if rejected:
        keep_tokens = min(keep_tokens, suffix[covered]) // 4
        minimum_tokens = 0
        input_tokens = min(input_tokens, suffix[covered] // 2)
    cut = next((index for index in boundaries if suffix[index] <= keep_tokens), boundaries[-1])
    pinned = _pinned_user(rows, cut, len(rows) - 1)
    folded = [row for row in rows[covered:cut] if pinned is None or row.id != pinned.id]
    if not folded or suffix[covered] - suffix[cut] < minimum_tokens:
        return None
    transcript = "\n\n".join(_row_text(row, bounded=True) for row in rows[covered:cut])
    earlier = f"{_SUMMARY_HEADER}\n{previous.summary}\n\n" if previous is not None else ""
    fixed = f"{SUMMARY_SYSTEM_PROMPT}{_SUMMARY_REQUEST}\n\n{earlier}"
    room = input_tokens * _BYTES_PER_TOKEN - len(fixed.encode("utf-8", errors="replace"))
    transcript = earlier + _clip_middle(transcript, max(0, room))
    return CompactionPlan(
        first_kept_message_id=rows[cut].id,
        marker_message_id=rows[-1].id,
        request=[
            ProviderMessage(role="system", content=SUMMARY_SYSTEM_PROMPT),
            ProviderMessage(role="user", content=f"{_SUMMARY_REQUEST}\n\n{transcript}"),
        ],
    )


def _clip_middle(value: str, limit: int) -> str:
    data = value.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return value
    gap = "\n\n[...]\n\n"
    limit = max(0, limit - len(gap))
    head, tail = data[: limit // 3], data[len(data) - limit * 2 // 3 :]
    return head.decode("utf-8", errors="ignore") + gap + tail.decode("utf-8", errors="ignore")


def bounded_summary(value: str, window: int) -> str:
    """A provider may ignore the output limit; an oversized summary must not fill the window."""
    limit = summary_reserve(window) * _BYTES_PER_TOKEN * 2
    return value.strip().encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")
