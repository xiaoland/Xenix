from __future__ import annotations

import io
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from docling_core.types.doc.document import DoclingDocument

from ...exceptions import ValidationError
from .contracts import (
    MAX_ANYDOC_BLOCKS,
    MAX_ANYDOC_MARKDOWN_BYTES,
    MAX_TEXT_LINE_CHARS,
    ParsedContent,
    ParserExecutionContext,
    format_mismatch,
)
from .text_decoding import reject_unsafe_text_controls

_ANYDOC_PROVIDER_ID = "anydoc"
_ANYDOC_DISTRIBUTION = "firecrawl-anydoc"
_ANYDOC_ERROR_CODES = {
    "EncryptedError": "knowledge_password_required",
    "MalformedError": "knowledge_anydoc_malformed",
    "MissingPartError": "knowledge_anydoc_malformed",
    "ResourceLimitError": "knowledge_anydoc_resource_limit",
    "UnsupportedError": "knowledge_anydoc_unsupported",
}
_MARKDOWN_HEADING = re.compile(r"^ {0,3}(#{1,6})[\t ]+(.+?)[\t ]*#*[\t ]*$")
_MARKDOWN_LIST_ITEM = re.compile(r"^ {0,12}([-+*]|\d+[.)])[\t ]+(.+)$")
_MARKDOWN_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^`]*)$")


class AnyDocParserProvider:
    provider_id = _ANYDOC_PROVIDER_ID
    backend = "anydoc-rust-markdown"
    package_distribution = _ANYDOC_DISTRIBUTION

    def parse(self, context: ParserExecutionContext) -> ParsedContent:
        return ParsedContent(
            _anydoc_convert(
                context.normalized.path,
                source_format=context.normalized.parser_format,
            )
        )


def _anydoc_convert(path: Path, *, source_format: str) -> DoclingDocument:
    try:
        import anydoc

        detected = anydoc.format_from_path(str(path))
        if detected != source_format:
            raise format_mismatch()
        markdown = anydoc.to_markdown(str(path))
    except ValidationError:
        raise
    except (ImportError, ModuleNotFoundError) as exc:
        raise ValidationError(
            "The local AnyDoc parser is unavailable.",
            error_code="knowledge_anydoc_dependency_failed",
            error_details={"diagnostic_code": "anydoc_dependency_error"},
            retryable=True,
        ) from exc
    except Exception as exc:
        error_name = type(exc).__name__
        error_code = _ANYDOC_ERROR_CODES.get(
            error_name,
            "knowledge_anydoc_conversion_failed",
        )
        raise ValidationError(
            "AnyDoc could not parse the document.",
            error_code=error_code,
            error_details={"diagnostic_code": _anydoc_diagnostic_code(error_name)},
            retryable=error_code
            in {
                "knowledge_password_required",
                "knowledge_anydoc_conversion_failed",
            },
        ) from exc
    if not isinstance(markdown, str):
        raise ValidationError(
            "AnyDoc returned an invalid document.",
            error_code="knowledge_anydoc_conversion_failed",
            error_details={"diagnostic_code": "anydoc_output_invalid"},
            retryable=True,
        )
    return _markdown_to_docling_document(markdown, name=path.stem)


def _anydoc_diagnostic_code(error_name: str) -> str:
    token = re.sub(r"(?<!^)(?=[A-Z])", "_", error_name).casefold()
    token = re.sub(r"[^a-z0-9_.-]+", "_", token).strip("_")
    return f"anydoc_{token or 'conversion_error'}"[:80]


def _markdown_to_docling_document(markdown: str, *, name: str) -> DoclingDocument:
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel, GroupLabel

    encoded_size = len(markdown.encode("utf-8"))
    if encoded_size < 1 or encoded_size > MAX_ANYDOC_MARKDOWN_BYTES:
        raise ValidationError(
            "AnyDoc output exceeds the supported size.",
            error_code="knowledge_anydoc_output_limit",
        )
    reject_unsafe_text_controls(markdown)
    document = DoclingDocument(name=name or "document")
    list_group = None
    count = 0
    for kind, marker, text in _markdown_blocks(markdown):
        if kind == "break":
            list_group = None
            continue
        count += 1
        if count > MAX_ANYDOC_BLOCKS:
            raise ValidationError(
                "AnyDoc output contains too many content blocks.",
                error_code="knowledge_anydoc_output_limit",
            )
        if kind == "item":
            if list_group is None:
                list_group = document.add_group(label=GroupLabel.LIST, name="list")
            document.add_list_item(text, enumerated=marker[0].isdigit(), marker=marker, parent=list_group)
            continue
        list_group = None
        if kind == "heading":
            document.add_heading(text, level=len(marker))
        elif kind == "code":
            document.add_code(text)
        else:
            document.add_text(DocItemLabel.PARAGRAPH, text)
    if not count:
        raise ValidationError(
            "AnyDoc returned no usable content.",
            error_code="knowledge_anydoc_malformed",
        )
    return document


class _Block(NamedTuple):
    kind: Literal["heading", "paragraph", "item", "code", "break"]
    marker: str
    text: str


def _markdown_blocks(markdown: str) -> Iterable[_Block]:
    """Blank lines separate lists. An unclosed code fence remains ordinary paragraph text."""
    lines = iter(_bounded_markdown_lines(markdown))
    paragraph: list[str] = []
    for raw_line in lines:
        line = raw_line.rstrip()
        fence = _MARKDOWN_FENCE.match(line)
        heading = _MARKDOWN_HEADING.match(line)
        item = _MARKDOWN_LIST_ITEM.match(line)
        if line and not (fence or heading or item):
            paragraph.append(line)
            continue
        if paragraph:
            yield _Block("paragraph", "", "\n".join(paragraph).strip())
            paragraph.clear()
        if fence:
            yield _read_fence(lines, fence.group(1))
        elif heading:
            yield _Block("heading", heading.group(1), heading.group(2).strip())
        elif item:
            yield _Block("item", item.group(1), item.group(2).strip())
        else:
            yield _Block("break", "", "")
    if paragraph:
        yield _Block("paragraph", "", "\n".join(paragraph).strip())


def _read_fence(lines: Iterator[str], marker: str) -> _Block:
    code: list[str] = []
    for raw in lines:
        closing = _MARKDOWN_FENCE.match(raw.rstrip())
        if closing and closing.group(1).startswith(marker):
            return _Block("code", marker, "\n".join(code).rstrip())
        code.append(raw)
    return _Block("paragraph", "", "\n".join((marker, *code)).strip())


def _bounded_markdown_lines(markdown: str) -> Iterable[str]:
    with io.StringIO(markdown, newline=None) as stream:
        while buffered_line := stream.readline(MAX_TEXT_LINE_CHARS + 2):
            raw_line = buffered_line.rstrip("\r\n")
            if len(raw_line) > MAX_TEXT_LINE_CHARS:
                raise ValidationError(
                    "AnyDoc output contains a line that is too long.",
                    error_code="knowledge_anydoc_output_limit",
                )
            yield raw_line
