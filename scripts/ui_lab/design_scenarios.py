from __future__ import annotations

from typing import cast

from PySide6.QtWidgets import QProgressDialog

from xenix.i18n import load_qt_translation
from xenix.ui.chatbot import ComposerAttachmentStatus, ThreadDetailView
from xenix.ui.dialogs import confirmation_dialog, style_progress_dialog

from .contracts import ScenarioContext, ScenarioHandle, no_cleanup, ready_immediately
from .scenarios import build_chat_mixed_timeline


def build_design_conversation(context: ScenarioContext) -> ScenarioHandle:
    handle = build_chat_mixed_timeline(context)
    view = cast(ThreadDetailView, handle.root)
    paths = [
        "C:/xenix-synthetic/quarterly-sales.csv",
        "C:/xenix-synthetic/regional-targets.xlsx",
    ]
    view.restore_composer("Compare the quarterly results with the regional targets.", paths)
    view.set_attachment_status(paths[0], ComposerAttachmentStatus.READY)
    view.set_attachment_status(paths[1], ComposerAttachmentStatus.FAILED, error="Synthetic import failed")
    return handle


def build_design_confirmation(context: ScenarioContext) -> ScenarioHandle:
    app = context.application
    translator = load_qt_translation(app, "zh_CN")
    app.installTranslator(translator)
    dialog = confirmation_dialog(
        None,
        "编辑消息",
        "重新发送这条消息会替换后续的对话记录。是否继续？",
        destructive=True,
        cancel_button=True,
    )

    def cleanup() -> None:
        app.removeTranslator(translator)
        translator.deleteLater()

    return ScenarioHandle(dialog, ready_immediately, cleanup)


def build_design_progress(_context: ScenarioContext) -> ScenarioHandle:
    dialog = QProgressDialog("正在下载更新", "", 0, 100)
    dialog.setWindowTitle("软件更新")
    dialog.setMinimumDuration(0)
    dialog.setCancelButton(None)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    dialog.setValue(42)
    style_progress_dialog(dialog)
    return ScenarioHandle(dialog, ready_immediately, no_cleanup)
