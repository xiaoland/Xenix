from __future__ import annotations

from collections.abc import Mapping

from ..knowledge_service import (
    KnowledgeMatch,
    KnowledgeRetrievalUnavailable,
    KnowledgeService,
)
from ..llm import AgentToolRegistry, ToolFailure, ToolSuccess
from ..llm.tool_protocol import (
    AgentTool,
    ToolExecutionContext,
)
from .tool_inputs import KnowledgeLookupInput
from .tool_results import KnowledgeExcerpt, KnowledgeLookupResult

KNOWLEDGE_LOOKUP_TOOL_NAME = "knowledge.lookup"
_RESULT_LIMIT = 5
_MAX_SOURCE_CHARS = 240
_MAX_EXCERPT_CHARS = 1600


def knowledge_lookup_tool(service: KnowledgeService) -> AgentTool[KnowledgeLookupInput]:
    def lookup(
        input_data: KnowledgeLookupInput,
        _context: ToolExecutionContext,
    ) -> ToolSuccess[KnowledgeLookupResult] | ToolFailure:
        try:
            result = service.retrieve(
                input_data.query,
                mode=input_data.mode,
                top_k=_RESULT_LIMIT,
            )
        except KnowledgeRetrievalUnavailable as exc:
            return ToolFailure(
                code=exc.error_code or "knowledge_retrieval_mode_unavailable",
                message=str(exc),
                details=dict(exc.error_details),
                repair_hints=tuple(exc.repair_hints),
                retryable=bool(exc.retryable),
            )

        return ToolSuccess(KnowledgeLookupResult(mode=result.mode, results=_public_results(result.matches)))

    return AgentTool(
        name=KNOWLEDGE_LOOKUP_TOOL_NAME,
        provider_name="knowledge_lookup",
        description=(
            "Search the user's Knowledge Library for business rules, definitions and experience; "
            "returns relevant source excerpts."
        ),
        input_model=KnowledgeLookupInput,
        implementation=lookup,
    )


def register_knowledge_lookup_tool(registry: AgentToolRegistry, service: KnowledgeService) -> None:
    registry.register(knowledge_lookup_tool(service))


def _public_results(matches: list[KnowledgeMatch]) -> list[KnowledgeExcerpt]:
    results: list[KnowledgeExcerpt] = []
    for match in matches[:_RESULT_LIMIT]:
        excerpt = match.quote.strip()[:_MAX_EXCERPT_CHARS]
        if not excerpt:
            continue
        result: KnowledgeExcerpt = {
            "source": _public_source(match.title),
            "excerpt": excerpt,
        }
        location = _public_location(match.locator)
        if location is not None:
            result["location"] = location
        results.append(result)
    return results


def _public_source(value: str) -> str:
    source = value.strip()
    looks_like_path = (
        "://" in source
        or "/" in source
        or "\\" in source
        or source.startswith("~")
        or (len(source) >= 2 and source[1] == ":")
    )
    if looks_like_path:
        source = source.split("?", 1)[0].split("#", 1)[0]
        source = source.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if source in {".", "..", "~"}:
        source = ""
    return (source or "Knowledge source")[:_MAX_SOURCE_CHARS]


def _public_location(locator: Mapping[str, object]) -> str | None:
    for key in ("page", "slide", "passage"):
        value = locator.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return f"{key} {value}"
    return None
