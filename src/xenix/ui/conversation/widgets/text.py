"""Auto-height text widgets used across the chatbot presentation."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QMimeData, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFocusEvent, QKeyEvent, QPalette, QResizeEvent, QTextOption, QWheelEvent
from PySide6.QtWidgets import (
    QFrame,
    QPlainTextEdit,
    QSizePolicy,
    QTextBrowser,
    QWidget,
)

from ...design import rich_text_style_sheet
from ...markdown_renderer import render_chat_markdown
from ..clipboard import MIME_TYPE, read_message_clipboard
from ..presentation import ArtifactResolver
from ..shimmer import LinkReadiness, LinkShimmer, mark_pending_links
from ..shortcuts import ConversationShortcuts, normalized_key, shortcut_key
from .artifacts import ArtifactPreviewDocument
from .common import _propagate_geometry_change


class AutoHeightTextBrowser(QTextBrowser):
    def __init__(
        self,
        *,
        artifact_resolver: ArtifactResolver | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._preview_document = ArtifactPreviewDocument(
            artifact_resolver=artifact_resolver,
            available_width=self.viewport().width(),
            device_pixel_ratio=self.devicePixelRatioF(),
            parent=self,
        )
        self.setDocument(self._preview_document)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.viewport().setAutoFillBackground(False)
        palette = QPalette(self.palette())
        palette.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
        self.setPalette(palette)
        self.viewport().setPalette(palette)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        text_option = self.document().defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDefaultTextOption(text_option)
        self.document().contentsChanged.connect(self._sync_height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_preview_context()
        self._sync_height()

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._update_preview_context()
            self._sync_height()
        return result

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()

    def set_artifact_resolver(self, resolver: ArtifactResolver | None) -> None:
        self._preview_document.set_artifact_resolver(resolver)

    def _update_preview_context(self) -> None:
        self._preview_document.update_preview_context(
            available_width=self.viewport().width(), device_pixel_ratio=self.devicePixelRatioF(),
        )

    def _sync_height(self) -> None:
        self.document().setTextWidth(self.viewport().width())
        document_height = self.document().size().height()
        margins = self.contentsMargins()
        height = int(document_height + margins.top() + margins.bottom() + self.frameWidth() * 2 + 2)
        self.setFixedHeight(max(1, height))
        self.verticalScrollBar().setValue(0)
        self.horizontalScrollBar().setValue(0)
        _propagate_geometry_change(self)


class MarkdownView(AutoHeightTextBrowser):
    """A Markdown run of an answer document. Links without a destination shimmer until they have one."""

    def __init__(self, ready: LinkReadiness, artifact_resolver: ArtifactResolver | None) -> None:
        super().__init__(artifact_resolver=artifact_resolver)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.document().setDefaultStyleSheet(rich_text_style_sheet())
        self._ready = ready
        self._links = LinkShimmer(self)
        self._markdown: tuple[str, bool] | None = None
        self._recheck = QTimer(self)
        self._recheck.setSingleShot(True)
        self._recheck.setInterval(2000)
        self._recheck.timeout.connect(self._render)

    def set_markdown(self, text: str, *, partial: bool = False) -> None:
        if self._markdown != (text, partial):
            self._markdown = (text, partial)
            self._render()

    def _render(self) -> None:
        if self._markdown is None:
            return
        markdown, waiting = mark_pending_links(self._markdown[0], self._ready, partial=self._markdown[1])
        self.setHtml(render_chat_markdown(markdown, inline_artifact_images=True))
        self._links.refresh()
        if waiting:
            self._recheck.start()


class AutoGrowingTextEdit(QPlainTextEdit):
    multiline_changed = Signal(bool)
    submit_requested = Signal()
    alternate_requested = Signal()
    attachment_paths_pasted = Signal(list)
    focus_changed = Signal(bool)

    def __init__(
        self,
        *,
        max_lines: int = 6,
        min_height: int = 34,
        horizontal_padding: int = 8,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._max_lines = max(1, max_lines)
        self._min_height = min_height
        self._multiline = False
        self.set_conversation_shortcuts(ConversationShortcuts())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.viewport().setAutoFillBackground(False)
        palette = QPalette(self.palette())
        palette.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
        self.setPalette(palette)
        self.viewport().setPalette(palette)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inset = max(0, horizontal_padding)
        self.setViewportMargins(inset, 2, inset, 6)
        self.document().setDocumentMargin(0)
        self.textChanged.connect(self._sync_height)
        self._sync_height()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_height()

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self.focus_changed.emit(True)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.focus_changed.emit(False)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        pressed = normalized_key(event.keyCombination())
        if pressed == self._send_key:
            event.accept()
            if not event.isAutoRepeat():
                self.submit_requested.emit()
            return
        if pressed == self._alternate_key:
            event.accept()
            if not event.isAutoRepeat():
                self.alternate_requested.emit()
            return
        super().keyPressEvent(event)

    def set_conversation_shortcuts(self, shortcuts: ConversationShortcuts) -> None:
        self._send_key = shortcut_key(shortcuts.send)
        self._alternate_key = shortcut_key(shortcuts.alternate)

    def canInsertFromMimeData(self, source: QMimeData) -> bool:
        return source.hasFormat(MIME_TYPE) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source: QMimeData) -> None:
        draft = read_message_clipboard(source)
        if draft is None:
            super().insertFromMimeData(source)
            return
        text, paths = draft
        self.insertPlainText(text)
        if paths:
            self.attachment_paths_pasted.emit(paths)

    def _sync_height(self) -> None:
        font_metrics = self.fontMetrics()
        line_height = max(1, font_metrics.lineSpacing())
        document = self.document()
        document.setTextWidth(max(1, self.viewport().width()))
        document.adjustSize()
        visual_line_count = self._visual_line_count()
        document_height = max(document.size().height(), visual_line_count * line_height)
        frame = self.contentsMargins()
        insets = self.viewportMargins()
        # Qt needs one extra pixel below an otherwise exact fit to avoid scrolling the last line.
        vertical_padding = frame.top() + frame.bottom() + insets.top() + insets.bottom() + 1
        min_height = max(self._min_height, line_height + vertical_padding)
        max_height = line_height * self._max_lines + vertical_padding
        desired_height = int(max(min_height, min(max_height, document_height + vertical_padding)))
        self.setFixedHeight(desired_height)
        should_scroll = document_height + vertical_padding > max_height
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if should_scroll else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _propagate_geometry_change(self)

        is_multiline = visual_line_count > 1
        if is_multiline != self._multiline:
            self._multiline = is_multiline
            self.multiline_changed.emit(is_multiline)

    def _visual_line_count(self) -> int:
        document = self.document()
        count = 0
        block = document.firstBlock()
        while block.isValid():
            layout = block.layout()
            count += max(1, layout.lineCount() if layout is not None else 1)
            block = block.next()
        return max(1, count)
