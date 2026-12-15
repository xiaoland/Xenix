"""Opt-in visual styles for Xenix Qt Widgets."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QEvent, QObject, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollBar,
    QSpinBox,
    QStyledItemDelegate,
    QTableWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from ..resources import package_resource_path
from .motion import ButtonFill, TabIndicator, duration, reveal, tween


@dataclass(frozen=True)
class _Colors:
    brand_orange: str = "#ED6609"
    ink: str = "#262626"
    muted: str = "#5F5F5F"
    canvas: str = "#FAFAFA"
    surface: str = "#FFFFFF"
    chrome: str = "#EFEFEF"
    sidebar: str = "#F2F2F2"
    subtle: str = "#F4F4F4"
    user_message: str = "#EFEFEF"
    line: str = "#DFDFDF"
    control_border: str = "#898989"
    action: str = "#2C2C2C"
    action_hover: str = "#434343"
    action_pressed: str = "#1F1F1F"
    on_action: str = "#FFFFFF"
    selected: str = "#E3E3E3"
    focus: str = "#696969"
    link: str = "#454545"
    button_neutral: str = "#EFEFEF"
    button_neutral_hover: str = "#E7E7E7"
    button_neutral_pressed: str = "#DFDFDF"
    button_disabled_text: str = "#707070"
    disabled: str = "#EEEEEE"
    success: str = "#236045"
    success_surface: str = "#E7F3EB"
    info: str = "#34516F"
    info_surface: str = "#E9F0F7"
    warning: str = "#745314"
    warning_surface: str = "#FBF2DB"
    error: str = "#982F3B"
    error_surface: str = "#FBECEF"


@dataclass(frozen=True)
class _Geometry:
    micro_gap: int = 4
    control_gap: int = 8
    content_gap: int = 12
    panel_padding: int = 16
    window_padding: int = 24
    control_radius: int = 6
    panel_radius: int = 10
    control_height: int = 34
    icon_size: int = 16
    sidebar_width: int = 232
    sidebar_min_width: int = 216
    sidebar_max_width: int = 440
    conversation_width: int = 880
    inspector_record_height: int = 54


COLORS = _Colors()
GEOMETRY = _Geometry()
WINDOWS_UI_FAMILY = "Segoe UI"
WINDOWS_CJK_FAMILY = "Microsoft YaHei UI"

TextRole = Literal["title", "heading", "body", "caption", "wordmark"]
ButtonRole = Literal["primary", "secondary", "quiet", "destructive", "navigation", "field"]
StatusTone = Literal["neutral", "info", "success", "warning", "error"]
PanelTone = Literal["surface", "subtle", "info", "warning", "error"]

_TYPE = {
    "title": (16.5, QFont.Weight.DemiBold),
    "heading": (12.0, QFont.Weight.DemiBold),
    "body": (10.5, QFont.Weight.Normal),
    "caption": (9.0, QFont.Weight.Normal),
    "wordmark": (13.5, QFont.Weight.DemiBold),
}

_TONES = {
    "neutral": (COLORS.muted, COLORS.disabled),
    "info": (COLORS.info, COLORS.info_surface),
    "success": (COLORS.success, COLORS.success_surface),
    "warning": (COLORS.warning, COLORS.warning_surface),
    "error": (COLORS.error, COLORS.error_surface),
}


@dataclass(frozen=True)
class _ButtonColors:
    background: str
    text: str
    hover: str
    pressed: str
    focus: str
    border: str = "transparent"


_BUTTONS = {
    "primary": _ButtonColors(
        COLORS.action, COLORS.on_action, COLORS.action_hover,
        COLORS.action_pressed, COLORS.control_border,
    ),
    "secondary": _ButtonColors(
        COLORS.button_neutral, COLORS.ink, COLORS.button_neutral_hover,
        COLORS.button_neutral_pressed, COLORS.focus,
    ),
    "quiet": _ButtonColors(
        "transparent", COLORS.muted, COLORS.button_neutral, COLORS.button_neutral_hover, COLORS.focus,
    ),
    "destructive": _ButtonColors(
        "transparent", COLORS.error, COLORS.error_surface, COLORS.button_neutral_hover, COLORS.error,
    ),
    "navigation": _ButtonColors(
        COLORS.chrome, COLORS.ink, COLORS.button_neutral_hover,
        COLORS.selected, COLORS.focus, COLORS.control_border,
    ),
    "field": _ButtonColors(
        COLORS.surface, COLORS.ink, COLORS.subtle, COLORS.button_neutral_hover,
        COLORS.focus, COLORS.control_border,
    ),
}


def _text_font(font: QFont, role: TextRole, *, weight: QFont.Weight | None = None) -> QFont:
    if sys.platform == "win32":
        families = [WINDOWS_UI_FAMILY, WINDOWS_CJK_FAMILY]
        if role == "wordmark":
            families.insert(0, "Segoe UI Variable Display")
        font.setFamilies(families)
    points, default_weight = _TYPE[role]
    font.setPointSizeF(points)
    font.setWeight(default_weight if weight is None else weight)
    return font


def configure_application_font(app: QApplication) -> None:
    """Keep Windows fallback families available to style sheets and text documents."""
    if sys.platform == "win32":
        app.setFont(_text_font(app.font(), "body"))


def apply_theme(root: QWidget, *, background: str = COLORS.canvas) -> None:
    """Apply surface colors and body typography to a widget subtree."""
    root.setFont(_text_font(root.font(), "body"))
    palette = root.palette()
    for role, value in (
        (QPalette.ColorRole.Window, background),
        (QPalette.ColorRole.Base, COLORS.surface),
        (QPalette.ColorRole.AlternateBase, COLORS.canvas),
        (QPalette.ColorRole.WindowText, COLORS.ink),
        (QPalette.ColorRole.Text, COLORS.ink),
        (QPalette.ColorRole.Button, COLORS.surface),
        (QPalette.ColorRole.ButtonText, COLORS.ink),
        (QPalette.ColorRole.PlaceholderText, COLORS.muted),
        (QPalette.ColorRole.Highlight, COLORS.selected),
        (QPalette.ColorRole.HighlightedText, COLORS.ink),
        (QPalette.ColorRole.Link, COLORS.link),
    ):
        palette.setColor(role, QColor(value))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(COLORS.muted))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(COLORS.muted))
    root.setPalette(palette)
    root.setAutoFillBackground(True)


def style_text(widget: QWidget, role: TextRole = "body") -> None:
    widget.setFont(_text_font(widget.font(), role))
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.WindowText, QColor(COLORS.muted if role == "caption" else COLORS.ink))
    widget.setPalette(palette)


def style_panel(
    panel: QFrame, tone: PanelTone = "surface", *, compact: bool = False, outline: bool = True,
) -> None:
    background = {
        "surface": COLORS.surface,
        "subtle": COLORS.subtle,
        "info": COLORS.info_surface,
        "warning": COLORS.warning_surface,
        "error": COLORS.error_surface,
    }[tone]
    radius = GEOMETRY.control_radius if compact else GEOMETRY.panel_radius
    border = f"1px solid {COLORS.line}" if outline else "0"
    panel.setProperty("xenixDesignPanel", True)
    panel.setStyleSheet(f"""
        QFrame[xenixDesignPanel="true"] {{
            background-color: {background};
            border: {border};
            border-radius: {radius}px;
        }}
    """)


def style_button(
    button: QPushButton | QToolButton, role: ButtonRole = "secondary", *, compact: bool = False,
    align_left: bool = False, interaction_fill: bool = True,
) -> None:
    colors = _BUTTONS[role]
    fill = button.findChild(ButtonFill, options=Qt.FindChildOption.FindDirectChildrenOnly)
    if fill is None:
        fill = ButtonFill(button)
    fill.configure(
        colors.background,
        colors.hover if interaction_fill else colors.background,
        colors.pressed if interaction_fill else colors.background,
        colors.focus, GEOMETRY.control_radius,
    )
    padding = GEOMETRY.micro_gap if compact else GEOMETRY.content_gap
    weight = QFont.Weight.DemiBold if role == "primary" else QFont.Weight.Medium
    button.setFont(_text_font(button.font(), "body", weight=weight))
    if not compact:
        button.setMinimumHeight(max(button.minimumHeight(), GEOMETRY.control_height))
        button.setIconSize(QSize(GEOMETRY.icon_size, GEOMETRY.icon_size))
    selector = "QToolButton" if isinstance(button, QToolButton) else "QPushButton"
    alignment = "text-align: left;" if align_left or role == "navigation" else ""
    button.setStyleSheet(f"""
        {selector} {{
            background-color: transparent;
            color: {colors.text};
            border: 1px solid {colors.border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 1px {padding}px;
            {alignment}
        }}
        {selector}:disabled {{
            background-color: {COLORS.canvas};
            color: {COLORS.button_disabled_text};
        }}
    """)


def style_combo(combo: QComboBox, *, compact: bool = False) -> None:
    background = COLORS.subtle if compact else COLORS.surface
    border = "transparent" if compact else COLORS.control_border
    combo.setMinimumHeight(max(combo.minimumHeight(), GEOMETRY.control_height))
    combo.setStyleSheet(f"""
        QComboBox {{
            background-color: {background};
            color: {COLORS.ink};
            border: 1px solid {border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 3px 0 3px {GEOMETRY.control_gap}px;
        }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: right center;
            width: 24px;
            border: 0;
            background: transparent;
        }}
        QComboBox::down-arrow {{
            image: none;
            width: 0px;
            height: 0px;
        }}
        QComboBox:hover {{ background-color: {COLORS.button_neutral_hover}; border-color: {COLORS.control_border}; }}
        QComboBox:focus {{ border-color: {COLORS.focus}; }}
        QComboBox:on {{ background-color: {COLORS.button_neutral_pressed}; border-color: {COLORS.focus}; }}
        QComboBox:disabled {{
            background-color: {COLORS.canvas};
            color: {COLORS.button_disabled_text};
            border-color: {COLORS.line};
        }}
    """)
    combo.setItemDelegate(QStyledItemDelegate(combo))
    if compact:
        combo.setLabelDrawingMode(QComboBox.LabelDrawingMode.UseDelegate)
    combo.view().setStyleSheet(f"""
        QListView {{
            background: {COLORS.surface};
            color: {COLORS.ink};
            border: 1px solid {COLORS.line};
            padding: {GEOMETRY.micro_gap}px;
            outline: none;
        }}
        QListView::item {{
            min-height: 26px;
            padding: 0 {GEOMETRY.micro_gap}px;
            border-radius: {GEOMETRY.control_radius}px;
        }}
        QListView::item:selected {{
            background: {COLORS.selected};
            color: {COLORS.ink};
        }}
    """)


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
        ms = duration(self._bar, 80 if visible else 155)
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


def style_list(view: QListWidget, *, transient_scrollbar: bool = False, focus_item: bool = False) -> None:
    style_scrollbar(view.verticalScrollBar(), transient=transient_scrollbar)
    focus_outline = (
        f"QListWidget::item:focus {{ border: 1px solid {COLORS.focus}; padding: 1px {GEOMETRY.micro_gap - 1}px; }}"
        if focus_item else f"QListWidget:focus {{ border-color: {COLORS.focus}; }}"
    )
    view.setStyleSheet(f"""
        QListWidget {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: {GEOMETRY.control_radius}px;
            outline: none;
        }}
        QListWidget::item {{
            border-radius: {GEOMETRY.control_radius}px;
            padding: 2px {GEOMETRY.micro_gap}px;
        }}
        QListWidget::item:hover {{ background: {COLORS.canvas}; }}
        QListWidget::item:selected {{ background: {COLORS.selected}; color: {COLORS.ink}; }}
        {focus_outline}
    """)


def style_menu(menu: QMenu, *, submenu_space: bool = False) -> None:
    right_padding = GEOMETRY.content_gap + (GEOMETRY.control_gap if submenu_space else 0)
    menu.setStyleSheet(f"""
        QMenu {{
            background: {COLORS.surface};
            color: {COLORS.ink};
            border: 1px solid {COLORS.line};
            padding: {GEOMETRY.micro_gap}px;
        }}
        QMenu::item {{
            padding: {GEOMETRY.micro_gap}px {right_padding}px {GEOMETRY.micro_gap}px {GEOMETRY.content_gap}px;
            border-radius: {GEOMETRY.control_radius}px;
        }}
        QMenu::item:selected {{ background: {COLORS.selected}; }}
        QMenu::item:disabled {{ color: {COLORS.button_disabled_text}; }}
    """)


def inspector_page_layout(widget: QWidget, *, inset: bool = False) -> QVBoxLayout:
    layout = QVBoxLayout(widget)
    padding = GEOMETRY.content_gap if inset else 0
    layout.setContentsMargins(padding, 0, padding, padding)
    layout.setSpacing(GEOMETRY.control_gap)
    return layout


def style_table(table: QTableWidget, *, transient_scrollbar: bool = False) -> None:
    table.setShowGrid(False)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    style_scrollbar(table.verticalScrollBar(), transient=transient_scrollbar)
    if transient_scrollbar:
        style_scrollbar(table.horizontalScrollBar(), transient=True)
    table.setStyleSheet(f"""
        QTableWidget {{
            background: {COLORS.surface};
            color: {COLORS.ink};
            border: 1px solid {COLORS.line};
            border-radius: {GEOMETRY.control_radius}px;
            selection-background-color: {COLORS.selected};
            selection-color: {COLORS.ink};
        }}
        QTableWidget:focus {{ border-color: {COLORS.focus}; }}
        QTableWidget::item {{
            padding: 0 {GEOMETRY.micro_gap}px;
        }}
        QHeaderView::section {{
            background: {COLORS.subtle};
            color: {COLORS.ink};
            border: 0;
            border-bottom: 1px solid {COLORS.line};
            padding: {GEOMETRY.micro_gap}px;
            font-weight: 600;
        }}
    """)


def style_tabs(tabs: QTabWidget) -> None:
    TabIndicator(tabs.tabBar(), COLORS.action)
    tabs.currentChanged.connect(lambda: reveal(tabs.currentWidget()))
    tabs.setStyleSheet(f"""
        QTabWidget::pane {{ border: 1px solid {COLORS.line}; background: {COLORS.surface}; }}
        QTabBar::tab {{
            color: {COLORS.muted};
            background: {COLORS.canvas};
            border-top: 2px solid transparent;
            border-bottom: 2px solid transparent;
            padding: {GEOMETRY.control_gap - 2}px {GEOMETRY.content_gap}px {GEOMETRY.control_gap}px;
        }}
        QTabBar::tab:hover {{ background: {COLORS.subtle}; }}
        QTabBar::tab:selected {{ color: {COLORS.ink}; }}
        QTabBar::tab:focus {{ border-top-color: {COLORS.focus}; }}
    """)


def style_input(
    editor: QLineEdit | QPlainTextEdit | QSpinBox | QKeySequenceEdit,
    *,
    invalid: bool = False,
    embedded: bool = False,
) -> None:
    if isinstance(editor, QPlainTextEdit):
        selector = "QPlainTextEdit"
    else:
        editor.setMinimumHeight(max(editor.minimumHeight(), GEOMETRY.control_height))
        if isinstance(editor, QSpinBox):
            selector = "QSpinBox"
        elif isinstance(editor, QKeySequenceEdit):
            selector = "QKeySequenceEdit QLineEdit"
        else:
            selector = "QLineEdit"
    border = COLORS.error if invalid else ("transparent" if embedded else COLORS.control_border)
    focus = COLORS.error if invalid else COLORS.focus
    background = "transparent" if embedded else COLORS.surface
    top_padding = 1 if embedded else GEOMETRY.micro_gap + 1
    focus_top_padding = 0 if embedded else GEOMETRY.micro_gap
    style = f"""
        {selector} {{
            background-color: {background};
            color: {COLORS.ink};
            border: 1px solid {border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: {top_padding}px {GEOMETRY.control_gap + 1}px {GEOMETRY.micro_gap + 1}px;
        }}
        {selector}:focus {{
            border: 2px solid {focus};
            padding: {focus_top_padding}px {GEOMETRY.control_gap}px {GEOMETRY.micro_gap}px;
        }}
        {selector}:disabled {{
            background-color: {COLORS.disabled};
            color: {COLORS.muted};
            border-color: {COLORS.disabled};
        }}
    """
    if isinstance(editor, QSpinBox):
        up = package_resource_path("chevron-up.svg").as_posix()
        down = package_resource_path("chevron-down.svg").as_posix()
        style += f"""
            QSpinBox {{ padding-right: 24px; }}
            QSpinBox::up-button, QSpinBox::down-button {{
                subcontrol-origin: border;
                width: 24px;
                border: 0;
                background: transparent;
            }}
            QSpinBox::up-button {{ subcontrol-position: top right; }}
            QSpinBox::down-button {{ subcontrol-position: bottom right; }}
            QSpinBox::up-arrow {{ image: url("{up}"); width: 10px; height: 10px; }}
            QSpinBox::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
            QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {COLORS.subtle}; }}
        """
    editor.setStyleSheet(style)


def style_checkbox(checkbox: QCheckBox) -> None:
    check = package_resource_path("check-mark.svg").as_posix()
    checkbox.setStyleSheet(f"""
        QCheckBox {{
            color: {COLORS.ink};
            spacing: {GEOMETRY.control_gap}px;
            border: 1px solid transparent;
            border-radius: {GEOMETRY.control_radius}px;
        }}
        QCheckBox:focus {{ border-color: {COLORS.focus}; }}
        QCheckBox::indicator {{
            width: 14px;
            height: 14px;
            background: {COLORS.surface};
            border: 1px solid {COLORS.control_border};
            border-radius: 4px;
        }}
        QCheckBox::indicator:checked {{
            background: {COLORS.action};
            border-color: {COLORS.action};
            image: url("{check}");
        }}
        QCheckBox::indicator:disabled {{ background: {COLORS.canvas}; border-color: {COLORS.line}; }}
        QCheckBox::indicator:checked:disabled {{ background: {COLORS.control_border}; }}
    """)


def style_status(label: QLabel, tone: StatusTone) -> None:
    foreground, background = _TONES[tone]
    label.setStyleSheet(f"""
        QLabel {{
            color: {foreground};
            background-color: {background};
            border-radius: {GEOMETRY.control_radius}px;
            padding: {GEOMETRY.micro_gap}px {GEOMETRY.control_gap}px;
        }}
    """)
