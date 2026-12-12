from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from PySide6.QtCore import QCoreApplication, QObject, QRunnable, Signal

from ..exceptions import ValidationError, report_exception
from ..services.paddle_ocr import (
    PaddleOcrState,
    PaddleOcrStatus,
)

LOGGER = logging.getLogger(__name__)


def ocr_phase_text(phase: str) -> str | None:
    return {
        "waiting_for_ocr": QCoreApplication.translate("OcrPreparation", "Waiting for OCR"),
        "checking_bundle": QCoreApplication.translate("OcrPreparation", "Checking OCR"),
        "refreshing_verification": QCoreApplication.translate("OcrPreparation", "Verifying installed OCR"),
        "downloading_bundle": QCoreApplication.translate("OcrPreparation", "Downloading OCR"),
        "extracting_bundle": QCoreApplication.translate("OcrPreparation", "Unpacking OCR"),
        "verifying_bundle": QCoreApplication.translate("OcrPreparation", "Verifying OCR"),
        "self_testing": QCoreApplication.translate("OcrPreparation", "Testing OCR"),
        "activating_bundle": QCoreApplication.translate("OcrPreparation", "Activating OCR"),
    }.get(phase)


def ocr_error_text(code: str | None) -> str | None:
    if not code:
        return None
    return {
        "knowledge_ocr_catalog_unavailable": QCoreApplication.translate(
            "OcrPreparation", "This build has no OCR component. Update Xenix and retry."
        ),
        "knowledge_ocr_download_failed": QCoreApplication.translate(
            "OcrPreparation", "Could not download OCR. Check your connection and retry."
        ),
        "knowledge_ocr_bundle_integrity_failed": QCoreApplication.translate(
            "OcrPreparation", "OCR verification failed. Retry to get a verified copy."
        ),
        "knowledge_ocr_self_test_failed": QCoreApplication.translate(
            "OcrPreparation", "The OCR self-test failed. Retry or update Xenix."
        ),
        "knowledge_ocr_cancelled": QCoreApplication.translate(
            "OcrPreparation", "OCR preparation was cancelled. Retry to continue importing."
        ),
        "knowledge_ocr_setup_failed": QCoreApplication.translate(
            "OcrPreparation", "Could not prepare OCR. Check free disk space and retry."
        ),
    }.get(code)


class PaddleOcrDeploymentPort(Protocol):
    def status_snapshot(self) -> PaddleOcrStatus: ...
    def verify_active(self) -> PaddleOcrStatus: ...
    def install(self, progress: Callable[[str], None] | None = None) -> PaddleOcrStatus: ...


class OcrStatusSignals(QObject):
    finished = Signal(int, object)


class OcrStatusTask(QRunnable):
    def __init__(self, deployment: PaddleOcrDeploymentPort, generation: int) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._deployment = deployment
        self._generation = generation
        self.signals = OcrStatusSignals()

    def run(self) -> None:
        try:
            status = self._deployment.status_snapshot()
            if status.state is PaddleOcrState.CHECKING:
                status = self._deployment.verify_active()
        except Exception as exc:
            report_exception(exc)
            status = PaddleOcrStatus(
                PaddleOcrState.REPAIR_REQUIRED,
                "status_unavailable",
            )
        self.signals.finished.emit(self._generation, status)


class OcrInstallSignals(QObject):
    phase = Signal(int, str)
    finished = Signal(int, object)


class OcrInstallTask(QRunnable):
    def __init__(self, deployment: PaddleOcrDeploymentPort, generation: int) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._deployment = deployment
        self._generation = generation
        self.signals = OcrInstallSignals()

    def run(self) -> None:
        try:
            status = self._deployment.install(lambda phase: self.signals.phase.emit(self._generation, phase))
        except Exception as exc:
            report_exception(exc)
            code = (
                exc.error_code
                if isinstance(exc, ValidationError)
                and isinstance(exc.error_code, str)
                and exc.error_code.startswith("knowledge_ocr_")
                else "knowledge_ocr_setup_failed"
            )
            LOGGER.warning("Local OCR setup failed: %s", code)
            status = PaddleOcrStatus(PaddleOcrState.FAILED, code)
        self.signals.finished.emit(self._generation, status)


__all__ = ["OcrInstallTask", "OcrStatusTask", "PaddleOcrDeploymentPort"]
