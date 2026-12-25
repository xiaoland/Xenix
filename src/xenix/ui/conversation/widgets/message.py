"""Chat message rendering and the custom-painted user-message card."""

from __future__ import annotations

import secrets

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QHideEvent, QPainter, QTextDocument, QTextOption
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ... import motion
from ...design import COLORS, GEOMETRY, rich_text_style_sheet, style_button, style_panel, style_progress_bar, style_text
from ...icons import EDIT_MESSAGE_ICON, icon
from ...markdown_renderer import render_chat_markdown
from ...semantic_identity import identify
from ..presentation import ArtifactResolver, ChatbotBlock, render_content_blocks
from .artifacts import ArtifactPreviewDocument
from .common import _propagate_geometry_change
from ..answer_stream import AnswerStream
from ..shimmer import PENDING_LINK, LinkReadiness, LinkShimmer, mark_pending_links
from .text import AutoHeightTextBrowser

USER_MESSAGE_BACKGROUND = QColor(COLORS.user_message)
USER_MESSAGE_DOCUMENT_STYLE_SHEET = f"""
body, p, li, pre, code, table, thead, tbody, tr, td, th {{
    color: {COLORS.ink};
}}
{rich_text_style_sheet()}
""".strip()


class UserMessageCard(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chatMessageUser")
        self.setAutoFillBackground(False)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(USER_MESSAGE_BACKGROUND)
        radius = GEOMETRY.panel_radius
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        super().paintEvent(event)


class UserMessageBody(QWidget):
    link_activated = Signal(str)

    def __init__(
        self,
        *,
        artifact_resolver: ArtifactResolver | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._document = ArtifactPreviewDocument(
            artifact_resolver=artifact_resolver,
            available_width=self.width(),
            device_pixel_ratio=self.devicePixelRatioF(),
            parent=self,
        )
        self._document.setDefaultStyleSheet(USER_MESSAGE_DOCUMENT_STYLE_SHEET)
        self._document.setDocumentMargin(0)
        self._document.setDefaultFont(self.font())
        text_option = self._document.defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self._document.setDefaultTextOption(text_option)
        self._document.contentsChanged.connect(self._sync_height)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def document(self) -> QTextDocument:
        return self._document

    def set_artifact_resolver(self, resolver: ArtifactResolver | None) -> None:
        self._document.set_artifact_resolver(resolver)

    def setHtml(self, html: str) -> None:
        self._document.setHtml(html)
        self._sync_height()
        self.update()

    def sizeHint(self) -> QSize:  # type: ignore[override]
        width = max(1, int(self._document.idealWidth()))
        height = max(1, int(self._document.size().height()))
        return QSize(width, height)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._update_preview_context()
        self._sync_height()

    def event(self, event) -> bool:  # type: ignore[override]
        result = super().event(event)
        if event.type() == QEvent.DevicePixelRatioChange:
            self._update_preview_context()
            self._sync_height()
        return result

    def _update_preview_context(self) -> None:
        self._document.update_preview_context(
            available_width=self.width(), device_pixel_ratio=self.devicePixelRatioF(),
        )

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        self._document.drawContents(painter)
        super().paintEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._anchor_at_event(event):
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            anchor = self._anchor_at_event(event)
            if anchor:
                self.link_activated.emit(anchor)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _sync_height(self) -> None:
        self._document.setTextWidth(max(1, self.width()))
        height = max(1, int(self._document.size().height()) + 2)
        if self.height() != height:
            self.setFixedHeight(height)
        _propagate_geometry_change(self)

    def _anchor_at_event(self, event) -> str:
        position = event.position() if hasattr(event, "position") else event.pos()
        return self._document.documentLayout().anchorAt(position)


class MarkdownView(AutoHeightTextBrowser):
    """A Markdown run of an answer document. Links without a destination shimmer until they have one."""

    def __init__(self, ready: LinkReadiness, artifact_resolver: ArtifactResolver | None) -> None:
        super().__init__(artifact_resolver=artifact_resolver)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.NoFrame)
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


class ChatMessageBubble(QFrame):
    link_activated = Signal(str)
    source_file_activated = Signal(str)
    edit_requested = Signal()
    copy_requested = Signal()

    def __init__(
        self,
        *,
        author: str,
        blocks: list[ChatbotBlock],
        artifact_resolver: ArtifactResolver | None = None,
        parent: QWidget | None = None,
        actions: bool = False,
    ) -> None:
        super().__init__(parent)
        self._author = author
        self._author_label: QLabel | None = None
        self._artifact_resolver = artifact_resolver
        self._ready = LinkReadiness(artifact_resolver)
        self._links: LinkShimmer | None = None
        self._recheck = QTimer(self)
        self._recheck.setSingleShot(True)
        self._recheck.setInterval(2000)
        self._recheck.timeout.connect(self._recheck_links)
        self._preview = False
        self._stream: AnswerStream | None = None
        self._source_attachment_targets: dict[str, str] = {}
        self._edit_button: QToolButton | None = None
        self._copy_button: QToolButton | None = None
        self._footer: QHBoxLayout | None = None
        self._footer_note: QWidget | None = None
        self._copied: QTimer | None = None
        self.setObjectName("chatMessageRow")

        if author == "You":
            card = UserMessageCard(self)
        else:
            card = QFrame(self)
            card.setObjectName(self._card_object_name(author, blocks))
            card.setFrameShape(QFrame.StyledPanel)
            card.setAutoFillBackground(False)
            if author != "Xenix":
                style_panel(card, "subtle" if author == "System" else "surface", outline=False)
            else:
                card.setFrameShape(QFrame.Shape.NoFrame)
        self._card = card

        card_layout = QVBoxLayout(card)
        card_layout.setObjectName("chatMessageCardLayout")
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(7)

        if self._shows_author(author, blocks):
            author_label = QLabel(self._display_author())
            self._author_label = author_label
            author_label.setObjectName("chatMessageAuthor")
            style_text(author_label, "heading")
            card_layout.addWidget(author_label)

        self._blocks = list(blocks)
        if author == "You":
            body = UserMessageBody(artifact_resolver=artifact_resolver, parent=card)
            self._browser = body
            body.setObjectName("chatMessageBody")
            body.link_activated.connect(self._handle_link_activated)
            body.setHtml(self._render_blocks(blocks))
            card_layout.addWidget(body)
        else:
            browser = AutoHeightTextBrowser(artifact_resolver=artifact_resolver)
            self._browser = browser
            browser.setObjectName("chatMessageBody")
            browser.setOpenLinks(False)
            browser.setOpenExternalLinks(False)
            browser.setFrameShape(QFrame.NoFrame)
            browser.document().setDefaultStyleSheet(rich_text_style_sheet())
            browser.anchorClicked.connect(self._handle_link_activated)
            self._links = LinkShimmer(browser)
            self._set_html(self._render_blocks(blocks))
            card_layout.addWidget(browser)

        row_layout = QHBoxLayout(self)
        row_layout.setObjectName("chatMessageRowLayout")
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)
        if author == "You":
            row_layout.addStretch(1)

        column = QVBoxLayout()
        column.setSpacing(3)
        column.addWidget(card)
        row_layout.addLayout(column, 0 if author == "You" else 1)

        if actions:
            footer = QHBoxLayout()
            footer.setSpacing(2)
            # User actions sit under the right-aligned bubble; answer actions
            # start where the answer text starts.
            if author == "You":
                footer.addStretch(1)
                # A plain pencil: the boxed pencil reads as "new", not "edit".
                self._edit_button = self._action_button("chat.message.edit", EDIT_MESSAGE_ICON)
                self._edit_button.clicked.connect(self.edit_requested.emit)
                footer.addWidget(self._edit_button)
            self._copy_button = self._action_button("chat.message.copy", "ph.copy")
            self._copy_button.clicked.connect(self.copy_requested.emit)
            footer.addWidget(self._copy_button)
            if author != "You":
                footer.addStretch(1)
            self._footer = footer
            column.addLayout(footer)
            self._translate_actions()

    def _action_button(self, identifier: str, icon_name: str) -> QToolButton:
        button = QToolButton(self)
        button.setAutoRaise(True)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setIcon(icon(icon_name))
        button.setIconSize(QSize(15, 15))
        button.setFixedSize(24, 24)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        style_button(button, "quiet", compact=True)
        identify(button, identifier)
        return button

    def attach_footer_note(self, note: QWidget) -> bool:
        """Show a turn note, such as token usage, on the answer's action row beside copy."""
        if self._footer is None or self._author == "You" or self._footer_note is not None:
            return False
        note.setParent(self)
        self._footer.insertWidget(self._footer.count() - 1, note, 0, Qt.AlignmentFlag.AlignVCenter)
        self._footer_note = note
        note.destroyed.connect(self._forget_footer_note)
        return True

    def clear_footer_note(self) -> None:
        note = self._footer_note
        if note is not None:
            note.destroyed.disconnect(self._forget_footer_note)
            self._footer_note = None
            note.hide()
            note.deleteLater()

    def _forget_footer_note(self) -> None:
        self._footer_note = None

    @property
    def is_user_message(self) -> bool:
        return self._author == "You"

    def confirm_copy(self) -> None:
        if self._copy_button is None:
            return
        if self._copied is None:
            self._copied = QTimer(self)
            self._copied.setSingleShot(True)
            self._copied.timeout.connect(self._translate_actions)
        self._copied.start(1350)
        self._translate_actions()

    def hideEvent(self, event: QHideEvent) -> None:
        if self._copied is not None and self._copied.isActive():
            self._copied.stop()
            self._translate_actions()
        super().hideEvent(event)

    def _translate_actions(self) -> None:
        if self._edit_button is not None:
            label = self.tr("Edit")
            self._edit_button.setAccessibleName(label)
            self._edit_button.setToolTip(label)
        if self._copy_button is not None:
            copied = self._copied is not None and self._copied.isActive()
            self._copy_button.setIcon(icon("ph.check", color=COLORS.success) if copied else icon("ph.copy"))
            self._copy_button.setAccessibleName(self.tr("Copy"))
            self._copy_button.setToolTip(self.tr("Copied") if copied else self.tr("Copy"))

    def _card_object_name(self, author: str, blocks: list[ChatbotBlock]) -> str:
        if author == "You":
            return "chatMessageUser"
        if author == "System":
            return "chatMessageSystem"
        return "chatMessageAssistant"

    def _shows_author(self, author: str, blocks: list[ChatbotBlock]) -> bool:
        return author not in {"You", "Xenix"}

    def _display_author(self) -> str:
        if self._author == "You":
            return self.tr("You")
        if self._author == "Tool":
            return self.tr("Tool")
        if self._author == "System":
            return self.tr("System")
        return self._author

    def _render_blocks(self, blocks: list[ChatbotBlock]) -> str:
        self._source_attachment_targets.clear()
        markdown, waiting = mark_pending_links(
            render_content_blocks(blocks, source_attachment_target_resolver=self._source_attachment_target),
            self._ready,
        )
        if waiting:
            # Ask again until the linked artifacts are ready to open.
            self._recheck.start()
        return render_chat_markdown(markdown, inline_artifact_images=True)

    def _set_html(self, html: str) -> None:
        self._browser.setHtml(html)
        if self._links is not None:
            self._links.refresh()

    def _recheck_links(self) -> None:
        if not self._preview and self._links is not None:
            self._set_html(self._render_blocks(self._blocks))

    def set_available_width(self, width: int) -> None:
        if self._card.objectName() == "chatMessageUser":
            self._card.setMinimumWidth(max(280, int(width * 0.6)))
            self._card.setMaximumWidth(max(320, int(width * 0.8)))
        elif self._card.objectName() == "chatMessageSystem":
            self._card.setMaximumWidth(max(320, int(width * 0.78)))

    _answer_progress: QProgressBar | None = None

    def set_answer_progress(self, active: bool) -> None:
        if active and self._answer_progress is None:
            progress = identify(QProgressBar(), "chat.answer.generating")
            if motion.duration(self, 200):
                progress.setRange(0, 0)
            else:
                progress.setRange(0, 1)
                progress.setValue(1)
            progress.setTextVisible(False)
            progress.setFixedHeight(5)
            style_progress_bar(progress)
            self._card.layout().addWidget(progress)
            self._answer_progress = progress
        if self._answer_progress is not None:
            self._answer_progress.setVisible(active)
            if active:
                self._show_answer_progress()

    def _show_answer_progress(self) -> None:
        assert self._answer_progress is not None
        title = self.tr("Building interactive answer…")
        self._answer_progress.setAccessibleName(title)
        self._set_html(title)

    def attach_answer(self, panel: QWidget) -> None:
        self._card.layout().addWidget(panel)
        panel.show()

    def show_static_text(self, visible: bool) -> None:
        """Hide the readable copy while a running answer document shows the same text itself."""
        self._browser.setVisible(visible)

    def markdown_view(self, text: str) -> MarkdownView:
        """A paragraph run of an answer document, rendered and linked like this message's own text."""
        view = MarkdownView(self._ready, self._artifact_resolver)
        view.anchorClicked.connect(self._handle_link_activated)
        view.set_markdown(text)
        return view

    @property
    def has_preview(self) -> bool:
        return self._preview

    def show_preview(self, text: str, *, document: bool) -> None:
        """Show the reply as it is being written. The committed message replaces this bubble."""
        self._preview = True
        if self._answer_progress is not None:
            self._answer_progress.setVisible(False)
        if document:
            if self._stream is None:
                self._stream = AnswerStream(self.markdown_view, self._card)
                self._card.layout().addWidget(self._stream)
                self._browser.setVisible(False)
            self._stream.update(text)
            return
        markdown, _ = mark_pending_links(text, self._ready, partial=True)
        self._set_html(render_chat_markdown(markdown, inline_artifact_images=True))

    def clear_preview(self) -> None:
        self._preview = False
        if self._stream is not None:
            self._stream.hide()
            self._stream.deleteLater()
            self._stream = None
            self._browser.setVisible(True)

    def set_blocks(self, blocks: list[ChatbotBlock]) -> None:
        self._blocks = list(blocks)
        self._set_html(self._render_blocks(self._blocks))

    def retranslate_ui(self) -> None:
        self._translate_actions()
        if self._author_label is not None:
            self._author_label.setText(self._display_author())
        if not self._preview:
            self._set_html(self._render_blocks(self._blocks))
        if self._answer_progress is not None and not self._answer_progress.isHidden():
            self._show_answer_progress()

    def _source_attachment_target(self, block: ChatbotBlock) -> str | None:
        if not block.is_openable:
            return None
        file_path = block.file_path
        if not file_path.strip():
            return None
        token = f"xenix-source://{secrets.token_urlsafe(18)}"
        self._source_attachment_targets[token] = file_path
        return token

    def _handle_link_activated(self, url) -> None:
        target = url.toString() if hasattr(url, "toString") else str(url)
        if target.startswith(PENDING_LINK):
            return
        source_path = self._source_attachment_targets.get(target)
        if source_path is not None:
            self.source_file_activated.emit(source_path)
            return
        self.link_activated.emit(target)
