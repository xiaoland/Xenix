"""Timeline event item widgets: tool calls, connection retries, usage."""

from __future__ import annotations


from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ....services.agent import ChatbotEvent, ChatbotEventStatus
from ...design import COLORS, rich_text_style_sheet, style_button, style_text
from ...icons import tool_icon
from ...markdown_renderer import render_chat_markdown
from ...semantic_identity import identify_repeated_item
from ..presentation import (
    ArtifactResolver,
    ChatbotBlock,
    UsagePayload,
    coerce_blocks,
    connection_attempt_counts,
    connection_retry_events,
    render_content_blocks,
    translate_tool_summary,
    usage_overview_text,
)
from .common import UNBOUNDED_WIDGET_WIDTH, _propagate_geometry_change
from .text import AutoHeightTextBrowser


class _DisclosureButton(QToolButton):
    def __init__(self, object_name: str) -> None:
        super().__init__()
        self.setObjectName(object_name)
        self.setFixedSize(28, 24)
        self.setAutoRaise(True)
        self.setArrowType(Qt.ArrowType.RightArrow)
        style_button(self, "quiet", compact=True)

    def set_expanded(self, expanded: bool) -> None:
        self.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)


class ToolCallItem(QFrame):
    link_activated = Signal(str)

    def __init__(
        self,
        event: ChatbotEvent,
        *,
        artifact_resolver: ArtifactResolver | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("chatToolCallItem")
        self._card = self
        self._event = event
        self._artifact_resolver = artifact_resolver
        self._expanded = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QVBoxLayout(self)
        layout.setObjectName("chatToolCallItemLayout")
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(6)

        header = self._header = QWidget(self)
        header.installEventFilter(self)
        header_layout = QHBoxLayout(header)
        header_layout.setObjectName("chatToolCallHeaderLayout")
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        self._icon_label = QLabel()
        self._icon_label.setObjectName("chatToolCallIcon")
        self._icon_label.setFixedWidth(22)
        self._icon_label.setAlignment(Qt.AlignCenter)

        self._summary_label = QLabel()
        self._summary_label.setObjectName("chatToolCallSummary")
        self._summary_label.setWordWrap(True)

        self._chevron_button = _DisclosureButton("chatToolCallChevron")
        self._chevron_button.clicked.connect(self._toggle_detail)

        header_layout.addWidget(self._icon_label, 0, Qt.AlignVCenter)
        header_layout.addWidget(self._summary_label, 1, Qt.AlignVCenter)
        header_layout.addWidget(self._chevron_button, 0, Qt.AlignVCenter)
        layout.addWidget(header)

        self._detail_browser = AutoHeightTextBrowser(artifact_resolver=artifact_resolver)
        self._detail_browser.document().setDefaultStyleSheet(rich_text_style_sheet())
        self._detail_browser.setObjectName("chatToolCallDetail")
        self._detail_browser.setOpenLinks(False)
        self._detail_browser.setOpenExternalLinks(False)
        self._detail_browser.setFrameShape(QFrame.NoFrame)
        self._detail_browser.anchorClicked.connect(self._handle_link_activated)
        layout.addWidget(self._detail_browser)

        self.set_event(event)

    def set_event(self, event: ChatbotEvent) -> None:
        self._event = event
        identify_repeated_item(
            self,
            role="chat.timeline.tool-call",
            item_reference=event.id,
        )
        identify_repeated_item(
            self._chevron_button,
            role="chat.tool-call.toggle-details",
            item_reference=event.id,
        )
        self._icon_label.setPixmap(tool_icon(event.icon_key).pixmap(QSize(16, 16), self.devicePixelRatioF()))
        self._summary_label.setText(self._summary_text(event))
        has_detail = bool(event.detail_blocks)
        self._header.setCursor(Qt.CursorShape.PointingHandCursor if has_detail else Qt.CursorShape.ArrowCursor)
        self._chevron_button.setVisible(has_detail)
        self._chevron_button.setEnabled(has_detail)
        if not has_detail:
            self._expanded = False
        self._chevron_button.set_expanded(self._expanded)
        toggle_label = self.tr("Hide result") if self._expanded else self.tr("Show result")
        self._chevron_button.setToolTip(toggle_label)
        self._chevron_button.setAccessibleName(toggle_label)
        self._detail_browser.setHtml(
            render_chat_markdown(self._detail_markdown(event), inline_artifact_images=False)
        )
        self._detail_browser.setVisible(has_detail and self._expanded)
        _propagate_geometry_change(self)

    def retranslate_ui(self) -> None:
        self.set_event(self._event)

    def set_available_width(self, width: int) -> None:
        self.setMaximumWidth(UNBOUNDED_WIDGET_WIDTH)

    @property
    def status(self) -> ChatbotEventStatus:
        return self._event.status

    @property
    def summary(self) -> str:
        return self._summary_label.text()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._header and event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self._toggle_detail()
            return True
        return super().eventFilter(watched, event)

    @property
    def details_expanded(self) -> bool:
        return self._expanded

    def set_details_expanded(self, expanded: bool) -> None:
        if self._event.detail_blocks and self._expanded != expanded:
            self._expanded = expanded
            self.set_event(self._event)

    def _toggle_detail(self) -> None:
        self.set_details_expanded(not self._expanded)

    def _handle_link_activated(self, url) -> None:
        self.link_activated.emit(url.toString())

    def _summary_text(self, event: ChatbotEvent) -> str:
        return translate_tool_summary(event.summary or "")

    def _detail_markdown(self, event: ChatbotEvent) -> str:
        return render_content_blocks(coerce_blocks(event.detail_blocks))


class ConnectionRetryItem(QFrame):
    def __init__(
        self,
        event: ChatbotEvent,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("chatConnectionRetryItem")
        self._card = self
        self._event = event
        self._expanded = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QVBoxLayout(self)
        layout.setObjectName("chatConnectionRetryItemLayout")
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(6)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setObjectName("chatConnectionRetryHeaderLayout")
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        self._icon_label = QLabel()
        self._icon_label.setObjectName("chatConnectionRetryIcon")
        self._icon_label.setFixedWidth(22)
        self._icon_label.setAlignment(Qt.AlignCenter)

        self._summary_label = QLabel()
        self._summary_label.setObjectName("chatConnectionRetrySummary")
        self._summary_label.setWordWrap(True)

        self._chevron_button = _DisclosureButton("chatConnectionRetryChevron")
        self._chevron_button.clicked.connect(self._toggle_detail)

        header_layout.addWidget(self._icon_label, 0, Qt.AlignVCenter)
        header_layout.addWidget(self._summary_label, 1, Qt.AlignVCenter)
        header_layout.addWidget(self._chevron_button, 0, Qt.AlignVCenter)
        layout.addWidget(header)

        self._detail_browser = AutoHeightTextBrowser()
        self._detail_browser.document().setDefaultStyleSheet(rich_text_style_sheet())
        self._detail_browser.setObjectName("chatConnectionRetryDetail")
        self._detail_browser.setFrameShape(QFrame.NoFrame)
        layout.addWidget(self._detail_browser)

        self.set_event(event)

    def set_event(self, event: ChatbotEvent) -> None:
        self._event = event
        identify_repeated_item(
            self,
            role="chat.timeline.connection-retry",
            item_reference=event.id,
        )
        identify_repeated_item(
            self._chevron_button,
            role="chat.connection-retry.toggle-details",
            item_reference=event.id,
        )
        self._icon_label.setPixmap(
            tool_icon(event.icon_key, color=COLORS.warning).pixmap(QSize(16, 16), self.devicePixelRatioF())
        )
        detail_blocks = coerce_blocks(event.detail_blocks)
        attempt_number, max_attempts = connection_attempt_counts(detail_blocks)
        self._summary_label.setText(
            self.tr("Connecting ({attempt}/{max})").format(
                attempt=attempt_number,
                max=max_attempts,
            )
        )
        has_detail = bool(detail_blocks)
        self._chevron_button.setVisible(has_detail)
        self._chevron_button.setEnabled(has_detail)
        if not has_detail:
            self._expanded = False
        self._chevron_button.set_expanded(self._expanded)
        toggle_label = self.tr("Hide details") if self._expanded else self.tr("Show details")
        self._chevron_button.setToolTip(toggle_label)
        self._chevron_button.setAccessibleName(toggle_label)
        self._detail_browser.setHtml(
            render_chat_markdown(
                self._connection_detail_markdown(detail_blocks),
                inline_artifact_images=False,
            )
        )
        self._detail_browser.setVisible(has_detail and self._expanded)
        _propagate_geometry_change(self)

    def retranslate_ui(self) -> None:
        self.set_event(self._event)

    def set_available_width(self, width: int) -> None:
        self.setMaximumWidth(UNBOUNDED_WIDGET_WIDTH)

    def _toggle_detail(self) -> None:
        if not self._event.detail_blocks:
            return
        self._expanded = not self._expanded
        self._chevron_button.set_expanded(self._expanded)
        self.set_event(self._event)

    def _connection_detail_markdown(self, detail_blocks: list[ChatbotBlock]) -> str:
        retry_events = connection_retry_events(detail_blocks)
        if not retry_events:
            return ""
        lines = ["### " + self.tr("LLM connection retry"), ""]
        for retry_event in retry_events:
            attempt_number = retry_event.attempt_number
            max_attempts = retry_event.max_attempts
            if attempt_number and max_attempts:
                lines.append(
                    "#### "
                    + self.tr("Attempt {attempt}/{max}").format(
                        attempt=attempt_number,
                        max=max_attempts,
                    )
                )
            else:
                lines.append("#### " + self.tr("Attempt"))
            error_code = retry_event.error_code.strip()
            if error_code:
                lines.append(
                    self.tr("Error code: `{code}`").format(code=error_code)
                )
            error_summary = retry_event.error_summary.strip()
            if error_summary:
                lines.append(error_summary)
            lines.append("")
        return "\n".join(lines).strip()


class UsageOverviewItem(QFrame):
    def __init__(
        self, event: ChatbotEvent, parent: QWidget | None = None,
        *, tooltip: Callable[[str, QLabel], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("chatUsageOverviewItem")
        self._event = event
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QHBoxLayout(self)
        layout.setObjectName("chatUsageOverviewLayout")
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(0)

        label = QLabel(self)
        self._label = label
        self._tooltip = tooltip
        self._conversation_id: str | None = None
        if tooltip:
            label.installEventFilter(self)
        label.setObjectName("chatUsageOverviewLabel")
        label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        style_text(label, "caption")

        layout.addWidget(label, 1)
        self.set_event(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ToolTip and self._tooltip and self._conversation_id:
            self._tooltip(self._conversation_id, self._label)
            return True
        return super().eventFilter(watched, event)

    def set_inline(self) -> None:
        """One line beside the answer's copy action instead of a row of its own."""
        self.setContentsMargins(6, 0, 0, 0)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._label.setWordWrap(False)
        self._label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def set_event(self, event: ChatbotEvent) -> None:
        self._event = event
        payload = UsagePayload.model_validate(event.usage_payload) if event.usage_payload else None
        self._conversation_id = payload.conversation_id if payload else None
        self._label.setText(usage_overview_text(payload))
        _propagate_geometry_change(self)

    def retranslate_ui(self) -> None:
        self.set_event(self._event)

    def set_available_width(self, width: int) -> None:
        self.setMaximumWidth(UNBOUNDED_WIDGET_WIDTH)
        self._label.setMaximumWidth(max(280, width))
