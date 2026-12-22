from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterable
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from ...exceptions import ValidationError
from ..knowledge_formats import KNOWLEDGE_FORMAT_REGISTRY, KnowledgeFormatRegistry
from ..knowledge_pdf import parse_native_pdf
from ..vision_ocr import VisionOcrService, VisionSession
from ..paddle_ocr import NATIVE_OCR_PROTOCOL_VERSION, PaddleOcrService, PaddleOcrSession
from .anydoc_adapter import AnyDocParserProvider
from .contracts import (
    MAX_OCR_RESULT_BYTES,
    MAX_SOURCE_BYTES,
    DocumentParserProvider,
    FileProbeResult,
    NormalizedSource,
    OcrBatchResult,
    ParsedContent,
    ParsePlan,
    ParseResult,
    ParserExecutionContext,
    bounded_json_sha256,
    installed_package,
    provider_map,
    read_text,
    runtime_package,
    sha256_file_bounded,
)

_OCR_PROJECTION_FAILURES = (
    ValidationError,
    OSError,
    TimeoutError,
    subprocess.SubprocessError,
)


class _TextParserProvider:
    provider_id = "text"
    backend = "xenix-txt-adapter"
    package_distribution = "docling-core"

    def parse(self, context: ParserExecutionContext) -> ParsedContent:
        return ParsedContent(_plain_text_docling_document(context.normalized.path))


class _PdfParserProvider:
    provider_id = "pdf"
    backend = "pdfium"
    package_distribution = "pypdfium2"

    def parse(self, context: ParserExecutionContext) -> ParsedContent:
        document = parse_native_pdf(context.normalized.path, text_pages=context.plan.native_text_pages)
        ocr_pages = context.plan.ocr_page_indexes
        if not ocr_pages:
            return ParsedContent(document, ocr=OcrBatchResult(unavailable_pages=tuple(context.plan.unavailable_pages)))
        assert context.ocr_executor is not None
        ocr = _append_ocr_pages(
            document,
            pdf_path=context.normalized.path,
            page_indexes=ocr_pages,
            unavailable_pages=context.plan.unavailable_pages,
            work_dir=context.work_dir,
            ocr_service=context.ocr_executor,
        )
        return ParsedContent(document, ocr=ocr)


class _ImageParserProvider:
    provider_id = "image"
    backend = "xenix-image-adapter"
    package_distribution = "docling-core"

    def parse(self, context: ParserExecutionContext) -> ParsedContent:
        document = _image_docling_document(context.normalized.path)
        if not context.plan.needs_ocr:
            return ParsedContent(document, ocr=OcrBatchResult(unavailable_pages=(1,)))
        staged_image = context.work_dir / f"ocr-image{context.normalized.path.suffix.lower()}"
        shutil.copyfile(context.normalized.path, staged_image)
        assert context.ocr_executor is not None
        payload = _recognize_projection(
            context.ocr_executor,
            staged_image,
            output_path=context.work_dir / "image-ocr.json",
        )
        if payload is None:
            return ParsedContent(document, ocr=OcrBatchResult(unavailable_pages=(1,), attempted_count=1))
        count = _append_ocr_text(document, payload, page_no=1)
        payload_hash = bounded_json_sha256(
            payload,
            label="OCR result",
            max_bytes=MAX_OCR_RESULT_BYTES,
        )
        return ParsedContent(
            document,
            ocr=OcrBatchResult(
                succeeded_pages=(1,),
                attempted_count=1,
                item_count=count,
                payload_hashes=((1, payload_hash),),
            ),
        )


class ParseExecutor:
    def __init__(
        self,
        ocr_service: PaddleOcrService | VisionOcrService | None = None,
        *,
        registry: KnowledgeFormatRegistry = KNOWLEDGE_FORMAT_REGISTRY,
        providers: tuple[DocumentParserProvider, ...] | None = None,
    ) -> None:
        self._ocr = ocr_service
        self._registry = registry
        providers = providers or (
            _TextParserProvider(),
            AnyDocParserProvider(),
            _PdfParserProvider(),
            _ImageParserProvider(),
        )
        self._providers = provider_map(
            providers,
            required_ids=registry.parser_provider_ids,
            kind="document parser",
        )

    @property
    def ocr_ready(self) -> bool:
        return self._ocr is not None and self._ocr.is_ready()

    def parse(
        self,
        normalized: NormalizedSource,
        plan: ParsePlan,
        *,
        probe: FileProbeResult,
        work_dir: Path,
        automatic_ocr: bool = False,
    ) -> ParseResult:
        """每份文件只打开一次识别会话。自动模式初始化失败交给准备任务，单页失败保留可用内容。"""
        capability = self._registry.capability_for_format(normalized.source_format)
        if (
            capability is None
            or capability.parser_format != normalized.parser_format
            or plan.parser_format != normalized.parser_format
        ):
            raise ValidationError("The selected Knowledge parse plan is invalid.")
        provider = self._providers[capability.parser_provider_id]
        parser_input_sha256 = sha256_file_bounded(
            normalized.path,
            max_bytes=MAX_SOURCE_BYTES,
        )
        with ExitStack() as stack:
            ocr_executor = self._open_ocr(stack, work_dir, automatic=automatic_ocr) if plan.needs_ocr else None
            ocr_runtime_descriptor = ocr_executor.runtime_descriptor.to_payload() if ocr_executor is not None else None
            content = provider.parse(
                ParserExecutionContext(
                    normalized=normalized,
                    plan=plan,
                    work_dir=work_dir,
                    ocr_executor=ocr_executor,
                )
            )
        parser_output_sha256 = _docling_document_sha256(content.document)
        ocr = content.ocr
        vision = isinstance(self._ocr, VisionOcrService)
        warnings = list(content.warnings)
        if ocr.unavailable_pages:
            warnings.append("ocr_projection_unavailable")
        return ParseResult(
            document=content.document,
            pipeline={
                "probe": dict(probe.facts),
                "normalizer": dict(normalized.descriptor),
                "router": _routing_evidence(plan, vision=vision),
                "parser": {
                    "content_ir": "DoclingDocument",
                    "version": 2,
                    "package": installed_package(provider.package_distribution),
                    "backend": provider.backend,
                    "options": {
                        "merge_strategy": plan.merge_strategy.value,
                        "parser_format": normalized.parser_format,
                    },
                    "status": "succeeded",
                    "input_sha256": parser_input_sha256,
                    "output_sha256": parser_output_sha256,
                },
                "ocr": _ocr_evidence(ocr, plan, normalized, parser_input_sha256, ocr_runtime_descriptor, vision=vision),
            },
            warnings=warnings,
            projections=ocr.projections(page_scoped=normalized.parser_format == "pdf"),
        )

    def _open_ocr(self, stack: ExitStack, work_dir: Path, *, automatic: bool) -> PaddleOcrSession | VisionSession:
        """Only startup errors can request automatic repair. A later projection failure belongs to its page."""
        assert self._ocr is not None
        try:
            return stack.enter_context(
                self._ocr.open_session(allowed_root=work_dir, log_path=work_dir / "paddle-ocr.log")
            )
        except _OCR_PROJECTION_FAILURES as exc:
            if not automatic:
                raise
            raise ValidationError(
                "The local OCR runtime could not start.",
                error_code="knowledge_ocr_initialize_failed",
                retryable=True,
            ) from exc


def _routing_evidence(plan: ParsePlan, *, vision: bool) -> dict[str, object]:
    return {
        "policy_version": plan.policy_version,
        "merge_strategy": plan.merge_strategy.value,
        "units": [
            {
                "scope": unit.scope,
                "route_id": unit.route_id.replace("paddleocr-", "apple-vision-") if vision else unit.route_id,
                "reason": unit.reason,
                **({"page": unit.page} if unit.page is not None else {}),
                **({"evidence": unit.evidence} if unit.evidence else {}),
            }
            for unit in plan.units
        ],
    }


def _ocr_evidence(
    ocr: OcrBatchResult,
    plan: ParsePlan,
    normalized: NormalizedSource,
    parser_input_sha256: str,
    ocr_runtime_descriptor: dict[str, object] | None,
    *,
    vision: bool,
) -> dict[str, object]:
    engine = "apple-vision" if vision else "paddle-inference"
    return {
        "service": engine,
        "package": runtime_package(
            engine,
            str(
                (ocr_runtime_descriptor or {}).get(
                    "engine_version",
                    "runtime-resolved",
                )
            ),
        ),
        "backend": "Vision.framework" if vision else "xenix-native-worker",
        "options": {
            "page_scoped": normalized.parser_format == "pdf",
            "projection": "text",
            **({} if vision else {"protocol": NATIVE_OCR_PROTOCOL_VERSION}),
        },
        "status": ocr.status,
        "ready": plan.ocr_ready,
        "input_sha256": parser_input_sha256,
        "output_sha256": _combined_projection_sha256(ocr.payload_hashes),
        "projection_count": len(ocr.succeeded_pages) + len(ocr.unavailable_pages),
        "attempted_count": ocr.attempted_count,
        "succeeded_count": len(ocr.succeeded_pages),
        "unavailable_count": len(ocr.unavailable_pages),
        **({"runtime": ocr_runtime_descriptor} if ocr_runtime_descriptor is not None else {}),
    }


def _docling_document_sha256(document: Any) -> str:
    try:
        exported = document.export_to_dict()
    except Exception as exc:
        raise ValidationError("Docling content cannot be hashed safely.") from exc
    return bounded_json_sha256(
        _redact_path_values_for_hash(exported),
        label="Docling content",
    )


def _redact_path_values_for_hash(value: Any, *, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {
            str(item_key): _redact_path_values_for_hash(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_path_values_for_hash(item, key=key) for item in value]
    if isinstance(value, str) and key in {"path", "uri"}:
        candidate = Path(value)
        if candidate.is_absolute() or "://" in value or value.startswith(("~", "\\\\")):
            return "<redacted-path>"
    return value


def _combined_projection_sha256(payload_hashes: Iterable[tuple[int, str]]) -> str | None:
    ordered = [{"ordinal": ordinal, "sha256": payload_sha256} for ordinal, payload_sha256 in payload_hashes]
    if not ordered:
        return None
    return bounded_json_sha256(ordered, label="OCR projection hashes", max_bytes=64 * 1024)


def _recognize_projection(
    ocr_service: PaddleOcrSession | VisionSession,
    image_path: Path,
    *,
    output_path: Path,
) -> dict[str, object] | None:
    """Return ``None`` only for expected OCR availability failures."""

    try:
        return ocr_service.recognize(image_path, output_path=output_path)
    except _OCR_PROJECTION_FAILURES:
        return None


def _plain_text_docling_document(path: Path):
    from docling_core.types.doc import DocItemLabel, DoclingDocument

    text = read_text(path)
    document = DoclingDocument(name=path.stem)
    for paragraph in (part.strip() for part in text.split("\n\n")):
        if paragraph:
            document.add_text(DocItemLabel.TEXT, paragraph)
    return document


def _image_docling_document(path: Path):
    from docling_core.types.doc import DoclingDocument

    document = DoclingDocument(name=path.stem)
    document.add_picture()
    return document


def _append_ocr_pages(
    document: Any,
    *,
    pdf_path: Path,
    page_indexes: list[int],
    unavailable_pages: list[int],
    work_dir: Path,
    ocr_service: PaddleOcrSession | VisionSession,
) -> OcrBatchResult:
    import pypdfium2

    succeeded_pages: list[int] = []
    payload_hashes: list[tuple[int, str]] = []
    item_count = 0
    pdf = pypdfium2.PdfDocument(pdf_path)
    try:
        for page_index in page_indexes:
            page = pdf[page_index]
            try:
                image_path = work_dir / f"ocr-page-{page_index + 1}.png"
                page_width, page_height = page.get_size()
                page.render(scale=2).to_pil().save(image_path)
            finally:
                page.close()
            output_path = work_dir / f"ocr-page-{page_index + 1}.json"
            payload = _recognize_projection(
                ocr_service,
                image_path,
                output_path=output_path,
            )
            page_number = page_index + 1
            if payload is None:
                unavailable_pages.append(page_number)
                continue
            item_count += _append_ocr_text(
                document, payload, page_no=page_number, page_size=(page_width, page_height)
            )
            succeeded_pages.append(page_number)
            payload_hashes.append(
                (
                    page_number,
                    bounded_json_sha256(
                        payload,
                        label="OCR result",
                        max_bytes=MAX_OCR_RESULT_BYTES,
                    ),
                )
            )
    finally:
        pdf.close()
    return OcrBatchResult(
        succeeded_pages=tuple(succeeded_pages),
        unavailable_pages=tuple(sorted(unavailable_pages)),
        attempted_count=len(page_indexes),
        item_count=item_count,
        payload_hashes=tuple(payload_hashes),
    )


def _append_ocr_text(
    document: Any, payload: Any, *, page_no: int, page_size: tuple[float, float] | None = None,
) -> int:
    from docling_core.types.doc import BoundingBox, DocItemLabel, ProvenanceItem

    count = 0
    for text, bbox in _ocr_text_boxes(payload):
        clean = text.strip()
        if not clean:
            continue
        if page_size and "width" in payload and "height" in payload:
            sx, sy = page_size[0] / payload["width"], page_size[1] / payload["height"]
            bbox = (bbox[0] * sx, bbox[1] * sy, bbox[2] * sx, bbox[3] * sy)
        document.add_text(
            DocItemLabel.TEXT,
            clean,
            prov=ProvenanceItem(
                page_no=page_no,
                bbox=BoundingBox(l=bbox[0], t=bbox[1], r=bbox[2], b=bbox[3]),
                charspan=(0, len(clean)),
            ),
        )
        count += 1
    return count


def _ocr_text_boxes(payload: Any) -> list[tuple[str, tuple[float, float, float, float]]]:
    matches: list[tuple[str, tuple[float, float, float, float]]] = []
    if isinstance(payload, dict):
        regions = payload.get("regions")
        if isinstance(regions, list):
            for region in regions:
                if not isinstance(region, dict):
                    continue
                matches.append(
                    (
                        str(region.get("text", "")),
                        _polygon_bbox(region.get("polygon")),
                    )
                )
            return matches
        texts = payload.get("rec_texts")
        polygons = payload.get("rec_polys") or payload.get("dt_polys") or []
        if isinstance(texts, list):
            for index, raw_text in enumerate(texts):
                polygon = polygons[index] if isinstance(polygons, list) and index < len(polygons) else None
                matches.append((str(raw_text), _polygon_bbox(polygon)))
        for value in payload.values():
            matches.extend(_ocr_text_boxes(value))
    elif isinstance(payload, list):
        for value in payload:
            matches.extend(_ocr_text_boxes(value))
    return matches


def _polygon_bbox(value: Any) -> tuple[float, float, float, float]:
    if isinstance(value, list):
        points = [point for point in value if isinstance(point, list) and len(point) >= 2]
        if points:
            xs = [float(point[0]) for point in points]
            ys = [float(point[1]) for point in points]
            return min(xs), min(ys), max(xs), max(ys)
    return 0.0, 0.0, 0.0, 0.0
