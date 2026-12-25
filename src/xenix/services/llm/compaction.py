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


_RESERVE_TOKENS = 16_384
_KEEP_RECENT_TOKENS = 20_000

# Occupancy comes from the usage providers report. Sizes of individual Messages are reported by nobody, so
# Messages added since the last report, what to keep and the summary input are estimated. Two bytes per
# token errs towards overestimating Latin text, CJK and JSON alike.
_BYTES_PER_TOKEN = 2
_MAX_TEXT_CHARS = 8_000
_MAX_ARGUMENTS_CHARS = 1_000
_MAX_RESULT_CHARS = 2_000


def reserve_tokens(window: int) -> int:
    """Room left free for the next answer, and for the summary when one is written."""
    return min(_RESERVE_TOKENS, window // 4)


def should_compact(occupancy: int, window: int) -> bool:
    return occupancy > window - reserve_tokens(window)


def context_occupancy(
    rows: list[ConversationMessageRow], compactions: Sequence[ConversationCompactionRow]
) -> int | None:
    """Tokens the latest response reported, plus an estimate of the Messages added since.

    A summary outdates every response before it. None means nothing has been reported yet.
    """
    marker = _index_of(rows, compactions[-1].marker_message_id) if compactions else None
    recent = rows if marker is None else rows[marker + 1 :]
    latest = next((index for index in range(len(recent) - 1, -1, -1) if recent[index].context_tokens), None)
    if latest is None:
        return None
    added = sum(_tokens(_row_text(row, bounded=False)) for row in recent[latest + 1 :])
    return (recent[latest].context_tokens or 0) + added


SUMMARY_SYSTEM_PROMPT = (
    "You write a working summary of a data analysis conversation so the same assistant can continue it. "
    "The conversation arrives as text to summarize; reply with the summary alone."
)
_SUMMARY_FORMAT = """Use these sections, and write their content in the language the user writes in:

## Goal
What the user wants to find out or produce, one line per goal.

## Preferences
Requirements, definitions and constraints the user stated.

## Progress
### Done
Completed analyses with their results and links.
### In progress
Work under way and where it stands.
### Blocked
Problems still in the way.

## Key decisions
Each decision with its reason.

## Next steps
What should happen next, in order.

## Critical context
Datasets with names, IDs, file names and relevant columns; key numbers with units and periods; open questions.

Keep each section concise, write "(none)" for an empty one, and copy names, IDs, links and figures exactly."""
_SUMMARY_REQUEST = f"Summarize the conversation above.\n\n{_SUMMARY_FORMAT}"
_UPDATE_REQUEST = (
    "The conversation above continues from the summary in <previous-summary>. Write the updated summary: carry "
    "over what still matters, add what is new, move finished work to Done and refresh the next steps.\n\n"
    + _SUMMARY_FORMAT
)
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
    is kept and the summary request carries at most half of the history.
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
    keep_tokens = min(_KEEP_RECENT_TOKENS, window // 4)
    minimum_tokens = keep_tokens // 4
    transcript_tokens = window - reserve_tokens(window)
    if rejected:
        keep_tokens = min(keep_tokens, suffix[covered]) // 4
        minimum_tokens = 0
        transcript_tokens = min(transcript_tokens, suffix[covered] // 2)
    cut = next((index for index in boundaries if suffix[index] <= keep_tokens), boundaries[-1])
    pinned = _pinned_user(rows, cut, len(rows) - 1)
    folded = [row for row in rows[covered:cut] if pinned is None or row.id != pinned.id]
    if not folded or suffix[covered] - suffix[cut] < minimum_tokens:
        return None
    transcript = "\n\n".join(_row_text(row, bounded=True) for row in rows[covered:cut])
    instructions = _SUMMARY_REQUEST
    if previous is not None:
        instructions = f"<previous-summary>\n{previous.summary}\n</previous-summary>\n\n{_UPDATE_REQUEST}"
    opening, closing = "<conversation>\n", f"\n</conversation>\n\n{instructions}"
    fixed = _tokens(f"{SUMMARY_SYSTEM_PROMPT}{opening}{closing}")
    transcript_tokens = min(transcript_tokens, window - reserve_tokens(window) - fixed)
    if transcript_tokens <= 0:
        return None
    transcript = _clip_middle(transcript, transcript_tokens * _BYTES_PER_TOKEN)
    return CompactionPlan(
        first_kept_message_id=rows[cut].id,
        marker_message_id=rows[-1].id,
        request=[
            ProviderMessage(role="system", content=SUMMARY_SYSTEM_PROMPT),
            ProviderMessage(role="user", content=opening + transcript + closing),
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
