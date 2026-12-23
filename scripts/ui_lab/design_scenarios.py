from __future__ import annotations

from typing import cast

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QProgressDialog, QPushButton, QVBoxLayout, QWidget

from xenix.i18n import load_qt_translation
from xenix.resources import package_resource_path
from xenix.ui.chatbot import ComposerAttachmentStatus, ThreadDetailView
from xenix.ui.design import (
    COLORS,
    GEOMETRY,
    ButtonRole,
    StatusTone,
    TextRole,
    apply_theme,
    style_button,
    style_input,
    style_panel,
    style_status,
    style_text,
)
from xenix.ui.dialogs import confirmation_dialog, style_progress_dialog

from .contracts import ScenarioContext, ScenarioHandle, no_cleanup, ready_immediately
from .scenarios import build_chat_mixed_timeline


def _text(text: str, role: TextRole = "body") -> QLabel:
    label = QLabel(text)
    style_text(label, role)
    return label


def _panel(title: str) -> tuple[QFrame, QVBoxLayout]:
    panel = QFrame()
    style_panel(panel)
    layout = QVBoxLayout(panel)
    padding = GEOMETRY.panel_padding
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(GEOMETRY.content_gap)
    layout.addWidget(_text(title, "heading"))
    return panel, layout


def build_design_foundations(_context: ScenarioContext) -> ScenarioHandle:
    root = QWidget()
    apply_theme(root)
    layout = QVBoxLayout(root)
    padding = GEOMETRY.window_padding
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(GEOMETRY.panel_padding)

    header = QHBoxLayout()
    logo = QLabel()
    logo.setPixmap(QIcon(str(package_resource_path("app-icon.svg"))).pixmap(QSize(44, 44)))
    header.addWidget(logo)
    header.addWidget(_text("Xenix 桌面设计系统", "title"), 1)
    layout.addLayout(header)

    colors, color_layout = _panel("品牌与界面色")
    swatches = QHBoxLayout()
    swatches.setSpacing(GEOMETRY.content_gap)
    for text, value in (
        ("Logo 橙", COLORS.brand_orange),
        ("炭黑", COLORS.ink),
        ("主操作", COLORS.action),
        ("工作区", COLORS.canvas),
        ("内容表面", COLORS.surface),
    ):
        chip = QVBoxLayout()
        chip.setSpacing(GEOMETRY.micro_gap)
        swatch = QFrame()
        swatch.setFixedHeight(36)
        swatch.setStyleSheet(
            f"background-color: {value}; border: 1px solid {COLORS.line}; "
            f"border-radius: {GEOMETRY.control_radius}px;"
        )
        chip.addWidget(swatch)
        chip.addWidget(_text(text))
        chip.addWidget(_text(value, "caption"))
        swatches.addLayout(chip, 1)
    color_layout.addLayout(swatches)
    layout.addWidget(colors)

    columns = QHBoxLayout()
    columns.setSpacing(GEOMETRY.content_gap)
    controls, control_layout = _panel("操作与输入")
    input_label = _text("会话名称")
    editor = QLineEdit("季度销售与区域达成率")
    input_label.setBuddy(editor)
    style_input(editor)
    control_layout.addWidget(input_label)
    control_layout.addWidget(editor)

    path_label = _text("数据文件")
    file_path = QLineEdit("regional-targets.xlsx")
    path_label.setBuddy(file_path)
    style_input(file_path, invalid=True)
    control_layout.addWidget(path_label)
    control_layout.addWidget(file_path)
    error_label = _text("导入失败，找不到文件", "caption")
    style_status(error_label, "error")
    control_layout.addWidget(error_label, alignment=Qt.AlignmentFlag.AlignLeft)

    buttons = QHBoxLayout()
    buttons.setSpacing(GEOMETRY.control_gap)
    examples: tuple[tuple[str, ButtonRole, bool], ...] = (
        ("保存", "primary", True),
        ("取消", "secondary", True),
        ("查看详情", "quiet", True),
        ("删除", "destructive", True),
        ("发送", "primary", False),
    )
    for caption, role, enabled in examples:
        button = QPushButton(caption)
        button.setEnabled(enabled)
        style_button(button, role)
        buttons.addWidget(button)
    buttons.addStretch()
    control_layout.addLayout(buttons)
    control_layout.addStretch()
    columns.addWidget(controls, 3)

    jobs, job_layout = _panel("任务状态")
    rows: tuple[tuple[str, str, StatusTone], ...] = (
        ("季度数据导入", "排队中", "neutral"),
        ("区域销售汇总", "运行中", "info"),
        ("门店需求预测", "已完成", "success"),
        ("目标文件校验", "需检查", "warning"),
        ("区域目标导入", "失败", "error"),
    )
    for task, status, tone in rows:
        row = QHBoxLayout()
        row.addWidget(_text(task), 1)
        badge = _text(status, "caption")
        style_status(badge, tone)
        row.addWidget(badge)
        job_layout.addLayout(row)
    job_layout.addStretch()
    columns.addWidget(jobs, 2)
    layout.addLayout(columns, 1)
    editor.setFocus()
    return ScenarioHandle(root, ready_immediately, no_cleanup)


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
