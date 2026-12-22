from __future__ import annotations

import json
import os
import shutil
import sys
import time
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

import pikepdf
import pypdfium2  # type: ignore[import-untyped]

from ..config import AppPaths, ensure_app_dirs
from ..release_config import ReleaseConfig
from .artifact_service import ArtifactService
from .knowledge_content_store import KnowledgeContentStore
from .knowledge_derivation_service import (
    KnowledgeDerivationService,
    KnowledgeDerivationView,
)
from .knowledge_document_lifecycle_service import KnowledgeDocumentLifecycleService
from .knowledge_import_service import KnowledgeImportResult, KnowledgeImportService
from .knowledge_import_worker import read_worker_result
from .knowledge_service import KnowledgeService
from .knowledge_vector_store import KnowledgeVectorRecord, LanceKnowledgeVectorStore
from .paddle_ocr import (
    PaddleOcrDeploymentService,
    PaddleOcrState,
    ReleasePaddleOcrBundleSource,
)
from .storage import StorageBootstrapService
from .storage.layout import knowledge_import_result_path
from .storage.repositories import KnowledgeRepository
from .vector_runtime import ensure_vector_runtime, uses_external_vector_runtime


def run_knowledge_packaged_smoke(paths: AppPaths) -> None:
    """Exercise Knowledge native/data boundaries from the running executable."""

    # OCR model paths are passed to a native Windows process. Keep this isolated
    # smoke topology deliberately short so it tests product behavior rather than
    # inheriting an arbitrarily deep CI/pytest temporary root.
    with TemporaryDirectory(prefix="xk-", dir=paths.temp) as temporary:
        root = Path(temporary)
        smoke_paths = ensure_app_dirs(
            AppPaths(
                home=root,
                config=root / "c",
                logs=root / "l",
                cache=root / "k",
                state=root / "s",
                temp=root / "t",
                artifacts=root / "a",
                resources=paths.resources,
            )
        )
        pdf_path = _smoke_pdf(root)

        worker_docx, worker_pptx = _smoke_document_formats(root, smoke_paths)

        _smoke_document_lifecycle(smoke_paths, pdf_path, worker_docx, worker_pptx)

        _smoke_vector_search(smoke_paths)

        vision = sys.platform == "darwin"
        if vision:
            from PIL import Image, ImageDraw, ImageFont

            image = Image.new("RGB", (1200, 270), "white")
            font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 100)
            ImageDraw.Draw(image).text((35, 35), "BOARDING PASS", font=font, fill="black")
            for suffix in ("png", "pdf"):
                sample = root / f"vision.{suffix}"
                image.save(sample)
                _verify_ocr_retrieval(smoke_paths, sample, generation_id=None)
            native_ocr_activated = native_ocr_retrieval = False
        else:
            native_ocr_activated, native_ocr_retrieval = _smoke_native_ocr(root, smoke_paths)

    marker = paths.state / "knowledge-smoke.json"
    marker.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "anydoc_rust_parser": True,
                "docling_ir": True,
                "pdfium_render": True,
                "pikepdf": True,
                "canonical_zstd": True,
                "import_worker_spawn": True,
                "spawned_docx_import": True,
                "spawned_pdf_import": True,
                "spawned_pptx_import": True,
                "document_removal": True,
                "same_sha_reimport": True,
                "lancedb": True,
                "vision_native_retrieval": vision,
                "paddle_native_deployment": not vision,
                "paddle_native_activation": native_ocr_activated,
                "paddle_native_retrieval": native_ocr_retrieval,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def _smoke_pdf(root: Path) -> Path:
    pdf_path = root / "knowledge-smoke.pdf"
    _write_simple_pdf(pdf_path, "Knowledge packaged smoke")

    with pikepdf.Pdf.open(pdf_path) as document:
        if len(document.pages) != 1:
            raise RuntimeError("pikepdf packaged Knowledge smoke failed.")

    pdfium_document = pypdfium2.PdfDocument(pdf_path)
    try:
        page = pdfium_document[0]
        try:
            image = page.render(scale=0.25).to_pil()
            if image.width < 1 or image.height < 1:
                raise RuntimeError("PDFium packaged Knowledge render failed.")
        finally:
            page.close()
    finally:
        pdfium_document.close()
    return pdf_path


def _smoke_document_formats(root: Path, smoke_paths: AppPaths) -> tuple[Path, Path]:
    # Keep heavy document runtimes operation-scoped. Importing Docling mutates the
    # process-wide ElementTree namespace registry, which must not affect unrelated
    # SVG generation merely because this smoke module was discovered.
    import anydoc
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel
    from docx import Document
    from pptx import Presentation

    seed_document = DoclingDocument(name="knowledge-packaged-smoke")
    seed_document.add_text(
        label=DocItemLabel.PARAGRAPH,
        text="Knowledge packaged smoke",
    )
    docling_document = seed_document
    if "Knowledge packaged smoke" not in docling_document.export_to_text():
        raise RuntimeError("Docling packaged Knowledge IR parse failed.")

    anydoc_rtf = root / "knowledge-anydoc-smoke.rtf"
    anydoc_rtf.write_bytes(b"{\\rtf1\\ansi Knowledge packaged AnyDoc Rust parser smoke}")
    if anydoc.format_from_path(str(anydoc_rtf)) != "rtf" or "AnyDoc Rust parser smoke" not in anydoc.to_markdown(
        str(anydoc_rtf)
    ):
        raise RuntimeError("AnyDoc packaged Knowledge parser failed.")

    worker_docx = root / "knowledge-worker-smoke.docx"
    worker_document = Document()
    worker_document.add_paragraph("Knowledge frozen worker smoke")
    worker_document.save(str(worker_docx))
    worker_pptx = root / "knowledge-worker-smoke.pptx"
    worker_presentation = Presentation()
    slide = worker_presentation.slides.add_slide(worker_presentation.slide_layouts[1])
    slide.shapes.title.text = "Knowledge presentation smoke"
    slide.placeholders[1].text = "Knowledge frozen presentation worker smoke"
    worker_presentation.save(str(worker_pptx))
    content_store = KnowledgeContentStore(smoke_paths)
    stored = content_store.write_canonical_bundle(
        envelope={"canonical_generation_id": "packaged-smoke"},
        docling_document=docling_document.export_to_dict(),
    )
    reopened = content_store.read_canonical_bundle(
        stored.relative_path,
        expected_envelope_sha256=stored.envelope_sha256,
        expected_content_ir_sha256=stored.content_ir_sha256,
    )
    if reopened.envelope.get("canonical_generation_id") != "packaged-smoke":
        raise RuntimeError("Zstandard canonical packaged Knowledge smoke failed.")
    return worker_docx, worker_pptx


def _smoke_document_lifecycle(smoke_paths: AppPaths, pdf_path: Path, worker_docx: Path, worker_pptx: Path) -> None:
    storage = StorageBootstrapService().initialize(smoke_paths)
    derivation = KnowledgeDerivationService(
        paths=smoke_paths,
        session_factory=storage.session_factory,
        start_worker=False,
    )
    knowledge = KnowledgeService(storage.session_factory)
    artifacts = ArtifactService(storage.session_factory)
    importer = KnowledgeImportService(
        paths=smoke_paths,
        session_factory=storage.session_factory,
        artifact_service=artifacts,
        knowledge_repository=KnowledgeRepository(),
        canonical_ready_notifier=derivation.enqueue_generation,
    )
    lifecycle = KnowledgeDocumentLifecycleService(
        session_factory=storage.session_factory,
    )
    try:
        imported_by_format = _import_documents(
            importer, smoke_paths, {"pdf": pdf_path, "docx": worker_docx, "pptx": worker_pptx}
        )
        pdf_import = imported_by_format["pdf"]
        pdf_derivation = _wait_for_derivation_handoff(
            derivation,
            pdf_import.import_id,
            failure_message="Spawned PDF derivation was not queued.",
        )
        if not derivation.derive_now(pdf_derivation.job_id).retrieval_ready or not any(
            hit.document_id == pdf_import.document_id and hit.locator.get("page") == 1
            for hit in knowledge.lookup("Knowledge packaged smoke", top_k=5)
        ):
            raise RuntimeError("Spawned PDF import did not reach Knowledge lookup.")
        presentation_import = imported_by_format["pptx"]
        derivation_view = _wait_for_derivation_handoff(
            derivation,
            presentation_import.import_id,
            failure_message="Spawned PPTX derivation was not queued.",
        )
        derived = derivation.derive_now(derivation_view.job_id)
        matches = knowledge.lookup("presentation worker smoke", top_k=5)
        if not derived.retrieval_ready or not any(
            hit.document_id == presentation_import.document_id and "presentation worker smoke" in hit.quote.casefold()
            for hit in matches
        ):
            raise RuntimeError("Spawned PPTX import did not reach Knowledge lookup.")
        source_bytes = worker_pptx.read_bytes()
        lifecycle.remove_document(presentation_import.document_id)
        if any(
            hit.document_id == presentation_import.document_id
            for hit in knowledge.lookup("presentation worker smoke", top_k=5)
        ):
            raise RuntimeError("Removed Knowledge document remained reachable through lookup.")
        if worker_pptx.read_bytes() != source_bytes:
            raise RuntimeError("Knowledge document removal changed the user source file.")
        reimported = importer.import_file(worker_pptx, timeout=180)
        if reimported.document_id != presentation_import.document_id or not reimported.reused_existing:
            raise RuntimeError("Removed Knowledge membership did not reactivate its identity.")
    finally:
        importer.shutdown()
        derivation.shutdown()
        storage.engine.dispose()


def _import_documents(
    importer: KnowledgeImportService, smoke_paths: AppPaths, sources: dict[str, Path]
) -> dict[str, KnowledgeImportResult]:
    imported_by_format = {}
    for source_format, source in sources.items():
        imported = importer.import_file(source, timeout=180)
        import_worker_result = read_worker_result(knowledge_import_result_path(smoke_paths, imported.import_id))
        if import_worker_result.worker_pid == os.getpid():
            raise RuntimeError("Knowledge import did not use a spawned worker.")
        if (
            import_worker_result.status != "succeeded"
            or import_worker_result.failure_stage is not None
            or import_worker_result.diagnostic_code is not None
        ):
            raise RuntimeError(f"Spawned {source_format.upper()} import worker result is invalid.")
        imported_by_format[source_format] = imported
    return imported_by_format


def _smoke_vector_search(smoke_paths: AppPaths) -> None:
    if uses_external_vector_runtime() and any(find_spec(name) for name in ("lancedb", "pyarrow")):
        raise RuntimeError("Vector packages were loaded before the first vector operation.")
    ensure_vector_runtime()
    vector_store = LanceKnowledgeVectorStore(smoke_paths)
    relative_path = vector_store.write_generation(
        generation_id=104,
        records=(
            KnowledgeVectorRecord(105, (1.0, 0.0, 0.0)),
            KnowledgeVectorRecord(106, (0.0, 1.0, 0.0)),
        ),
        dimensions=3,
        corpus_fingerprint="corpus-smoke",
        profile_fingerprint="profile-smoke",
    )
    if vector_store.search(relative_path, query_vector=(0.9, 0.1, 0.0), limit=1) != [105]:
        raise RuntimeError("LanceDB packaged Knowledge search failed.")


def _smoke_native_ocr(root: Path, smoke_paths: AppPaths) -> tuple[bool, bool]:
    ocr_archive_value = os.environ.get("XENIX_KNOWLEDGE_OCR_SMOKE_ARCHIVE", "").strip()
    ocr_deployment = PaddleOcrDeploymentService(smoke_paths)
    if ocr_deployment.status_snapshot().state is not PaddleOcrState.NOT_INSTALLED:
        raise RuntimeError("Fresh native OCR deployment state is invalid.")
    catalog = ocr_deployment.catalog
    if catalog is not None and (
        catalog.protocol_version != 2
        or not catalog.runtime_id.startswith("paddle-inference-")
        or not catalog.artifact_name.endswith(".zip")
    ):
        raise RuntimeError("Packaged native OCR catalog is invalid.")
    native_ocr_activated = False
    native_ocr_retrieval = False
    if ocr_archive_value:
        if catalog is None:
            raise RuntimeError("Packaged native OCR catalog is missing.")
        ocr_archive = Path(ocr_archive_value).resolve()
        if not ocr_archive.is_file() or ocr_archive.name != catalog.artifact_name:
            raise RuntimeError("Packaged native OCR smoke archive is invalid.")
        cached_archive = smoke_paths.cache / "knowledge-ocr" / "downloads" / catalog.artifact_name
        cached_archive.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ocr_archive, cached_archive)
        ocr_deployment = PaddleOcrDeploymentService(
            smoke_paths,
            bundle_source=ReleasePaddleOcrBundleSource(
                catalog,
                ReleaseConfig(releases_oss_public_url="https://knowledge-ocr-smoke.invalid"),
            ),
        )
        phases: list[str] = []
        installed = ocr_deployment.install(phases.append)
        if installed.state is not PaddleOcrState.READY or phases[-1:] != ["ready"]:
            raise RuntimeError("Packaged native OCR activation failed.")
        runtime = ocr_deployment.open_runtime()
        if not runtime.executable_path.is_file():
            raise RuntimeError("Packaged native OCR executable is unavailable after activation.")
        native_ocr_activated = True

        _smoke_ocr_retrieval(root, smoke_paths, runtime.generation_id)
        native_ocr_retrieval = True
    return native_ocr_activated, native_ocr_retrieval


def _smoke_ocr_retrieval(root: Path, smoke_paths: AppPaths, generation_id: str) -> None:
    ocr_image_value = os.environ.get(
        "XENIX_KNOWLEDGE_OCR_SMOKE_IMAGE",
        "",
    ).strip()
    ocr_image = Path(ocr_image_value).resolve() if ocr_image_value else None
    if ocr_image is None or not ocr_image.is_file():
        raise RuntimeError("Packaged native OCR smoke image is unavailable.")
    image_header = ocr_image.read_bytes()[:8]
    image_suffix = ".jpg" if image_header.startswith(b"\xff\xd8\xff") else ".png"
    import_image = root / f"native-ocr-retrieval{image_suffix}"
    shutil.copy2(ocr_image, import_image)
    _verify_ocr_retrieval(smoke_paths, import_image, generation_id)


def _verify_ocr_retrieval(smoke_paths: AppPaths, import_image: Path, generation_id: str | None) -> None:
    ocr_storage = StorageBootstrapService().initialize(smoke_paths)
    knowledge = KnowledgeService(ocr_storage.session_factory)
    derivation = KnowledgeDerivationService(
        paths=smoke_paths,
        session_factory=ocr_storage.session_factory,
        start_worker=False,
    )
    importer = KnowledgeImportService(
        paths=smoke_paths,
        session_factory=ocr_storage.session_factory,
        artifact_service=ArtifactService(ocr_storage.session_factory),
        knowledge_repository=KnowledgeRepository(),
        canonical_ready_notifier=derivation.enqueue_generation,
    )
    try:
        imported = importer.import_file(import_image, timeout=180)
        derivation_view = _wait_for_derivation_handoff(
            derivation,
            imported.import_id,
            failure_message="Native OCR derivation was not queued.",
        )
        derived = derivation.derive_now(derivation_view.job_id)
        if not derived.retrieval_ready:
            raise RuntimeError("Native OCR retrieval projection is unavailable.")
        matches = knowledge.lookup("BOARDING", document_ids=[imported.document_id], top_k=5)
        if not matches or "BOARDING" not in matches[0].quote:
            raise RuntimeError("Native OCR text did not reach Knowledge lookup.")
        worker_result = read_worker_result(knowledge_import_result_path(smoke_paths, imported.import_id))
        recorded_runtime = worker_result.pipeline.get("ocr", {}).get("runtime")
        key, expected = ("engine", "apple-vision") if generation_id is None else ("generation_id", generation_id)
        if not isinstance(recorded_runtime, dict) or recorded_runtime.get(key) != expected:
            raise RuntimeError("Native OCR runtime provenance was not recorded.")

    finally:
        importer.shutdown()
        derivation.shutdown()
        ocr_storage.engine.dispose()


def _wait_for_derivation_handoff(
    service: KnowledgeDerivationService,
    import_id: int,
    *,
    failure_message: str,
    timeout: float = 10.0,
) -> KnowledgeDerivationView:
    """Wait for the post-commit Import→Derivation handoff to become visible."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = service.status_for_import(import_id)
        if view is not None:
            return view
        time.sleep(0.02)
    raise RuntimeError(failure_message)


def _write_simple_pdf(path: Path, text: str) -> None:
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    payload = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(payload))
        payload.extend(f"{index} 0 obj\n".encode("ascii"))
        payload.extend(body)
        payload.extend(b"\nendobj\n")
    xref = len(payload)
    payload.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    payload.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        payload.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    payload.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    path.write_bytes(payload)
