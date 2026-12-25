"""Workbench pickers keep native popup input and animate only the visible edge."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QRect, QSignalBlocker, Qt, QVariantAnimation
from PySide6.QtGui import QHideEvent, QIcon, QPaintEvent, QPainter, QRegion, QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QWidget

from ..resources import package_resource_path
from .design import style_combo
from . import motion


class Picker(QComboBox):
    def __init__(self, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self._arrow = QIcon(str(package_resource_path("chevron-down.svg")))
        self._fraction = 0.0
        self._above = False
        self._exit: QLabel | None = None
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._place)
        self._slide.finished.connect(self._clear_exit)
        style_combo(self, compact=compact)
        self._popup = self.view().window()
        self._popup.installEventFilter(self)

    def fit_choices(self, minimum: int, maximum: int) -> None:
        """Reserve label, optional icon and arrow space without widening the composer."""
        metrics = self.fontMetrics()
        text = max((metrics.horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        icon = self.iconSize().width() + 5 if not self.itemIcon(0).isNull() else 0
        self.setFixedWidth(min(maximum, max(minimum, text + icon + 46)))
        self.view().setMinimumWidth(min(360, text + icon + 32))

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.hasFocus() or self._popup.isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()

    def showPopup(self) -> None:
        # Escape cancels the choice but leaves Qt's view on the previewed row.
        if self.currentIndex() >= 0:
            current = self.model().index(self.currentIndex(), self.modelColumn(), self.rootModelIndex())
            self.view().setCurrentIndex(current)
        # Qt's built-in roll displays a non-interactive copy before showing the
        # list. Suppress it only during this call so keys reach the list at once.
        effect = Qt.UIEffect.UI_AnimateCombo
        enabled = QApplication.isEffectEnabled(effect)
        if enabled:
            QApplication.setEffectEnabled(effect, False)
        try:
            super().showPopup()
            self._align_popup()
        finally:
            if enabled:
                QApplication.setEffectEnabled(effect, True)

    def _align_popup(self) -> None:
        """Open the list right below the field and at least as wide, as the Windows styles do.

        The macOS style starts the list over the field, inset and narrower than it.
        """
        popup = self._popup
        origin = self.mapToGlobal(QPoint(0, 0))
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        width = max(popup.width(), self.width())
        height = popup.height()
        below = origin.y() + self.height()
        fits_below = below + height <= screen.bottom() or origin.y() - height < screen.top()
        top = below if fits_below else origin.y() - height
        left = max(screen.left(), min(origin.x(), screen.right() - width + 1))
        if popup.geometry() != QRect(left, top, width, height):
            popup.setGeometry(left, top, width, height)
            self._above = not fits_below
            self._place(self._fraction)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._popup:
            if event.type() == QEvent.Type.Show:
                self._above = self._popup.geometry().center().y() < self.mapToGlobal(self.rect().center()).y()
                self._clear_exit()
                self._move_edge(True)
            elif event.type() == QEvent.Type.Hide:
                self._popup.clearMask()
                self._move_edge(False)
        return super().eventFilter(watched, event)

    def _move_edge(self, opening: bool) -> None:
        self._slide.stop()
        target = 1.0 if opening else 0.0
        ms = motion.duration(self, 155 if opening else 110)
        ms = round(ms * abs(target - self._fraction) ** 0.5)
        if not ms or not self.window().isActiveWindow():
            self._place(target)
            return
        if not opening:
            # Let Qt release the grab immediately. The final frame can extend
            # beyond the owner, so it needs its own non-interactive surface.
            flags = Qt.WindowType
            self._exit = QLabel(
                self, flags.ToolTip | flags.FramelessWindowHint | flags.WindowTransparentForInput
                | flags.WindowDoesNotAcceptFocus | flags.NoDropShadowWindowHint,
            )
            self._exit.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self._exit.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            edge = Qt.AlignmentFlag.AlignBottom if self._above else Qt.AlignmentFlag.AlignTop
            self._exit.setAlignment(Qt.AlignmentFlag.AlignLeft | edge)
            self._exit.setPixmap(self._popup.grab())
        with QSignalBlocker(self._slide):
            self._slide.setEasingCurve(QEasingCurve.Type.OutCubic if opening else QEasingCurve.Type.InQuad)
            self._slide.setDuration(ms)
            self._slide.setStartValue(self._fraction)
            self._slide.setEndValue(target)
            self._slide.start()
        self._place(self._fraction)
        if self._exit is not None:
            self._exit.show()

    def _place(self, fraction: float) -> None:
        self._fraction = fraction
        popup = self._popup
        height = max(1, round(popup.height() * fraction))
        top = popup.height() - height if self._above else 0
        visible = QRect(0, top, popup.width(), height)
        if self._exit is not None:
            self._exit.setGeometry(visible.translated(popup.pos()))
        elif popup.isVisible():
            if fraction == 1.0:
                popup.clearMask()
            else:
                popup.setMask(QRegion(visible))
        self.update()

    def _clear_exit(self) -> None:
        if self._exit is not None:
            self._exit.hide()
            self._exit.clear()
            self._exit.deleteLater()
            self._exit = None

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._slide.stop()
        self._fraction = 0.0
        self._clear_exit()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.translate(self.width() - 13, self.height() // 2)
            painter.rotate(180 * self._fraction)
            mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            self._arrow.paint(painter, QRect(-6, -6, 12, 12), Qt.AlignmentFlag.AlignCenter, mode)
