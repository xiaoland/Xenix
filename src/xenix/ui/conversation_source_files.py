"""Register and open local source files in one conversation draft."""

from pathlib import Path

from PySide6.QtCore import QCoreApplication, QUrl
from PySide6.QtGui import QDesktopServices

from ..exceptions import XenixError, report_exception
from ..services.agent.source_attachments import SourceAttachmentInput
from .chatbot import ComposerAttachmentStatus, ThreadDetailView
from .conversation.inputs import DraftAttachment


def register_source_attachment(
    view: ThreadDetailView, draft: dict[str, DraftAttachment], file_path: str,
) -> None:
    source_path = Path(file_path).expanduser().resolve()
    normalized_path = str(source_path)
    if normalized_path in draft:
        return
    view.set_attachment_status(
        normalized_path,
        ComposerAttachmentStatus.PENDING,
    )
    try:
        attachment = resolve_source_input(normalized_path)
    except Exception as exc:
        if not isinstance(exc, XenixError):
            report_exception(exc)
        view.set_attachment_status(
            normalized_path,
            ComposerAttachmentStatus.FAILED,
            error=str(exc),
        )
        view.show_operation_error(str(exc))
        return
    draft[normalized_path] = attachment
    view.set_attachment_status(
        normalized_path,
        ComposerAttachmentStatus.READY,
    )


def resolve_source_input(file_path: str) -> SourceAttachmentInput:
    source_path = Path(file_path).expanduser().resolve(strict=True)
    if not source_path.is_file():
        raise ValueError(QCoreApplication.translate("MainWindow", "The selected source path is not a file."))
    return SourceAttachmentInput(file_path=str(source_path))


def open_source_file(file_path: str) -> None:
    """Open an ephemeral Chatbot source target without treating it as an Artifact."""

    try:
        source_path = Path(file_path).expanduser().resolve(strict=True)
    except OSError, RuntimeError:
        return
    if source_path.is_file():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(source_path)))
