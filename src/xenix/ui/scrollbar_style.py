"""Persistent scrollbars and transient scrollbar visibility for styled views."""

from PySide6.QtCore import QEvent, QObject, QPropertyAnimation, QTimer
from PySide6.QtWidgets import QGraphicsOpacityEffect, QScrollBar
from shiboken6 import isValid

from ..resources import package_resource_path
from . import motion
from .design_tokens import COLORS
from .motion import tween


class _ScrollThumb(QObject):
    def __init__(self, bar: QScrollBar) -> None:
        super().__init__(bar)
        self._bar = bar
        self._effect = QGraphicsOpacityEffect(bar)
        self._effect.setOpacity(0.0)
        bar.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._visible = False
        self._hovering = False
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(800)
        self._timeout.timeout.connect(self._conceal_when_idle)
        bar.valueChanged.connect(self._reveal)
        bar.sliderReleased.connect(self._conceal_when_idle)
        bar.installEventFilter(self)
        bar.setStyleSheet(f"""
            QScrollBar:vertical {{ background: transparent; width: 10px; border: 0; margin: 0; }}
            QScrollBar:horizontal {{ background: transparent; height: 10px; border: 0; margin: 0; }}
            QScrollBar::handle:vertical {{
                background: {COLORS.control_border}; border: 2px solid transparent; border-radius: 5px; min-height: 24px;
            }}
            QScrollBar::handle:horizontal {{
                background: {COLORS.control_border}; border: 2px solid transparent; border-radius: 5px; min-width: 24px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
        """)

    def _set_visible(self, visible: bool) -> None:
        if self._visible == visible:
            return
        self._visible = visible
        target = float(visible)
        ms = motion.duration(self._bar, 80 if visible else 155)
        if ms:
            tween(self._fade, self._effect.opacity(), target, ms)
        else:
            self._fade.stop()
            self._effect.setOpacity(target)

    def _reveal(self, _value: int) -> None:
        if self._bar.isVisible():
            self._set_visible(True)
            self._timeout.start()

    def _conceal_when_idle(self) -> None:
        if not self._hovering and not self._timeout.isActive() and not self._bar.isSliderDown():
            self._set_visible(False)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isValid(self._bar) and isValid(self._timeout):
            if event.type() == QEvent.Type.Enter:
                self._hovering = True
                self._set_visible(True)
            elif event.type() == QEvent.Type.Leave:
                self._hovering = False
                self._conceal_when_idle()
            elif event.type() == QEvent.Type.Hide:
                self._hovering = False
                self._timeout.stop()
                self._fade.stop()
                self._visible = False
                self._effect.setOpacity(0.0)
        return super().eventFilter(watched, event)


def style_scrollbar(bar: QScrollBar, *, transient: bool = False) -> None:
    if transient:
        _ScrollThumb(bar)
        return

    up = package_resource_path("chevron-up.svg").as_posix()
    down = package_resource_path("chevron-down.svg").as_posix()
    bar.setStyleSheet(f"""
        QScrollBar:vertical {{
            background: transparent;
            border: 0;
            width: 14px;
            margin: 14px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {COLORS.control_border};
            border: 3px solid {COLORS.canvas};
            border-radius: 6px;
            min-height: 24px;
        }}
        QScrollBar::handle:vertical:hover {{ background: {COLORS.muted}; }}
        QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {{
            background: transparent;
            height: 14px;
            border: 0;
            subcontrol-origin: margin;
        }}
        QScrollBar::sub-line:vertical {{ subcontrol-position: top; }}
        QScrollBar::add-line:vertical {{ subcontrol-position: bottom; }}
        QScrollBar::up-arrow:vertical {{ image: url("{up}"); }}
        QScrollBar::down-arrow:vertical {{ image: url("{down}"); }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    """)
