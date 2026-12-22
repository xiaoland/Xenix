"""Native drag-and-drop targets and hover overlay for the composer."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QDropEvent, QFont
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from ..design import style_panel, style_text
from .presentation import SUPPORTED_DATASET_SUFFIXES


class ComposerDrop(QObject):
    def __init__(
        self, shell: QWidget, targets: tuple[QWidget, ...], *,
        can_drop: Callable[[], bool], add_files: Callable[[list[str]], None],
        layout_controls: Callable[[], None],
    ) -> None:
        super().__init__(shell)
        self._shell = shell
        self._can_drop = can_drop
        self._add_files = add_files
        self._layout_controls = layout_controls
        self._overlay = QFrame(shell)
        self._overlay.setObjectName("composerDropOverlay")
        self._overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._overlay.setAutoFillBackground(True)
        self._overlay.setFrameShape(QFrame.Shape.StyledPanel)
        self._overlay.setFrameShadow(QFrame.Shadow.Raised)
        style_panel(self._overlay, "info")
        composer_drop_layout = QVBoxLayout(self._overlay)
        composer_drop_layout.setContentsMargins(12, 10, 12, 10)
        composer_drop_layout.setSpacing(3)
        composer_drop_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._title = QLabel()
        self._title.setObjectName("composerDropTitle")
        style_text(self._title, "heading")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        composer_drop_title_font = QFont(self._title.font())
        composer_drop_title_font.setBold(True)
        self._title.setFont(composer_drop_title_font)

        self._hint = QLabel()
        self._hint.setObjectName("composerDropHint")
        style_text(self._hint, "caption")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)

        composer_drop_layout.addWidget(self._title)
        composer_drop_layout.addWidget(self._hint)
        self._overlay.hide()

        for widget in (shell, *targets):
            widget.setAcceptDrops(True)
            widget.installEventFilter(self)

    def retranslate(self, title: str, hint: str) -> None:
        self._title.setText(title)
        self._hint.setText(hint)

    def hide(self) -> None:
        self._overlay.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if watched is self._shell and kind == QEvent.Type.Resize:
            self._overlay.setGeometry(self._shell.rect())
            self._layout_controls()
        if kind == QEvent.Type.DragLeave:
            if watched is self._shell or watched is self._shell.parentWidget():
                self.hide()
            return False
        if not isinstance(event, QDropEvent):
            return False
        paths = self._paths(event) if self._can_drop() else []
        if not paths:
            self.hide()
            event.ignore()
            return True
        if kind == QEvent.Type.Drop:
            self.hide()
            self._add_files(paths)
        else:
            self._overlay.setGeometry(self._shell.rect())
            self._overlay.show()
            self._overlay.raise_()
        event.acceptProposedAction()
        return True

    @staticmethod
    def _paths(event: QDropEvent) -> list[str]:
        mime_data = event.mimeData()
        if mime_data is None:
            return []
        paths = (url.toLocalFile() for url in mime_data.urls() if url.isLocalFile())
        return [path for path in paths if Path(path).suffix.lower() in SUPPORTED_DATASET_SUFFIXES]
