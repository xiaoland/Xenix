from pathlib import Path
from unittest.mock import Mock

import pytest

from xenix.services.knowledge_pdf import PdfPageEvidence, PdfPageTextState
from xenix.services.knowledge_pipeline import MergeStrategy, NormalizedSource, OcrBatchResult, ParserRouter
from xenix.services.paddle_ocr import PaddleOcrDeploymentService, PaddleOcrState, PaddleOcrStatus


def test_pdf_plan_keeps_suspect_native_text_and_maps_page_numbers_once(monkeypatch, tmp_path: Path) -> None:
    pages = [
        PdfPageEvidence(page, state, (), 0, 0, 0, 0, 0, 0, 0, 0)
        for page, state in enumerate(
            [PdfPageTextState.CREDIBLE, PdfPageTextState.SUSPECT, PdfPageTextState.ABSENT], start=1,
        )
    ]
    monkeypatch.setattr("xenix.services.knowledge_pipeline.routing.probe_pdf_pages", lambda path: pages)
    source = NormalizedSource(tmp_path / "test.pdf", "pdf", "pdf", {})
    router = ParserRouter()
    ready = router.route(source, ocr_ready=True)
    missing = router.route(source, ocr_ready=False)
    assert ready.merge_strategy is missing.merge_strategy is MergeStrategy.APPEND_PDF_PAGES
    assert ready.native_text_pages == missing.native_text_pages == {1, 2}
    assert ready.needs_ocr and ready.ocr_page_indexes == [1, 2]
    assert not missing.needs_ocr and missing.ocr_page_indexes == []
    assert missing.unavailable_pages == [2, 3]
    assert ready.unavailable_pages == []


@pytest.mark.parametrize("automatic", [True, False])
def test_workspace_read_leaves_automatic_ocr_verification_to_scheduler(monkeypatch, app_paths, automatic):
    deployment = PaddleOcrDeploymentService(app_paths, automatic=automatic)
    candidate = PaddleOcrStatus(PaddleOcrState.CHECKING)
    ready = PaddleOcrStatus(PaddleOcrState.READY)
    verify = Mock(return_value=ready)
    monkeypatch.setattr(deployment, "status_snapshot", lambda: candidate)
    monkeypatch.setattr(deployment, "verify_active", verify)
    assert deployment.workspace_status() == (candidate if automatic else ready)
    assert verify.call_count == (0 if automatic else 1)


def test_recognition_evidence_distinguishes_missing_partial_and_failed_projections():
    assert OcrBatchResult().status == "not_requested"
    mixed = OcrBatchResult(succeeded_pages=(2,), unavailable_pages=(3,), attempted_count=2, item_count=8)
    assert mixed.status == "partial"
    assert mixed.projections(page_scoped=True) == [
        {"kind": "ocr_text", "status": "ready", "items": 8, "pages": [2]},
        {"kind": "ocr_text", "status": "unavailable", "pages": [3]},
    ]
    failed = OcrBatchResult(unavailable_pages=(1,), attempted_count=1)
    assert failed.status == "unavailable"
    assert failed.projections(page_scoped=False) == [{"kind": "ocr_text", "status": "unavailable"}]
