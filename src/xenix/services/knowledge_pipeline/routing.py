from __future__ import annotations

from ...exceptions import ValidationError
from ..knowledge_formats import KNOWLEDGE_FORMAT_REGISTRY, KnowledgeFormatRegistry
from ..knowledge_pdf import PdfPageTextState, probe_pdf_pages
from .contracts import (
    MergeStrategy,
    NormalizedSource,
    ParsePlan,
    ParsePlanUnit,
    ParserRouteProvider,
    TextProjection,
    provider_map,
)

_ANYDOC_PROVIDER_ID = "anydoc"


class _TextRouteProvider:
    provider_id = "text"

    def plan(self, normalized: NormalizedSource, *, ocr_ready: bool) -> ParsePlan:
        return ParsePlan(
            "txt",
            "txt",
            (ParsePlanUnit("document", "xenix-text", "decoded_text"),),
            MergeStrategy.DOCUMENT,
            ocr_ready=ocr_ready,
        )


class _AnyDocRouteProvider:
    provider_id = _ANYDOC_PROVIDER_ID

    def plan(self, normalized: NormalizedSource, *, ocr_ready: bool) -> ParsePlan:
        return ParsePlan(
            normalized.source_format,
            normalized.parser_format,
            (
                ParsePlanUnit(
                    "document",
                    f"anydoc-{normalized.parser_format}",
                    "validated_local_document",
                ),
            ),
            MergeStrategy.DOCUMENT,
            ocr_ready=ocr_ready,
        )


class _PdfRouteProvider:
    provider_id = "pdf"

    def plan(self, normalized: NormalizedSource, *, ocr_ready: bool) -> ParsePlan:
        units: list[ParsePlanUnit] = []
        for evidence in probe_pdf_pages(normalized.path):
            payload = evidence.to_payload()
            if evidence.text_state is PdfPageTextState.CREDIBLE:
                route_id = TextProjection.NATIVE
                reason = "native_text_credible"
            elif ocr_ready:
                route_id = (
                    TextProjection.PAGE
                    if evidence.text_state is PdfPageTextState.ABSENT
                    else TextProjection.HYBRID
                )
                reason = f"native_text_{evidence.text_state.value}"
            else:
                route_id = TextProjection.UNAVAILABLE
                reason = f"ocr_unavailable_for_{evidence.text_state.value}_text"
            units.append(ParsePlanUnit(
                "page", route_id.value, reason, evidence.page, payload,
                include_native_text=evidence.text_state is not PdfPageTextState.ABSENT,
            ))
        return ParsePlan(
            "pdf",
            "pdf",
            tuple(units),
            MergeStrategy.APPEND_PDF_PAGES,
            policy_version=3,
            ocr_ready=ocr_ready,
        )


class _ImageRouteProvider:
    provider_id = "image"

    def plan(self, normalized: NormalizedSource, *, ocr_ready: bool) -> ParsePlan:
        units = [ParsePlanUnit("image", "docling-image-shell", "image_content_ir")]
        units.append(
            ParsePlanUnit(
                "image",
                TextProjection.IMAGE.value if ocr_ready else TextProjection.UNAVAILABLE.value,
                "ocr_ready" if ocr_ready else "ocr_unavailable",
            )
        )
        return ParsePlan(
            normalized.source_format,
            "image",
            tuple(units),
            MergeStrategy.PRESERVE_IMAGE,
            ocr_ready=ocr_ready,
        )


class ParserRouter:
    """Select explainable parse routes through an extensible provider registry."""

    def __init__(
        self,
        providers: tuple[ParserRouteProvider, ...] | None = None,
        *,
        registry: KnowledgeFormatRegistry = KNOWLEDGE_FORMAT_REGISTRY,
    ) -> None:
        self._registry = registry
        providers = providers or (
            _TextRouteProvider(),
            _AnyDocRouteProvider(),
            _PdfRouteProvider(),
            _ImageRouteProvider(),
        )
        self._providers = provider_map(
            providers,
            required_ids=registry.route_provider_ids,
            kind="parser route",
        )

    def route(self, normalized: NormalizedSource, *, ocr_ready: bool) -> ParsePlan:
        """按格式与页面证据选路。自动导入先假设 OCR 可用，仅当计划需要识别时才请求准备组件。"""
        capability = self._registry.capability_for_format(normalized.source_format)
        if capability is None or capability.parser_format != normalized.parser_format:
            raise ValidationError("No Knowledge parser route is registered for this format.")
        provider = self._providers[capability.route_provider_id]
        return provider.plan(normalized, ocr_ready=ocr_ready)
