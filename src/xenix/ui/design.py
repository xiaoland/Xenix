"""Opt-in visual styles for Xenix Qt Widgets."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollBar,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QToolButton,
    QWidget,
)

from ..resources import package_resource_path


@dataclass(frozen=True)
class _Colors:
    brand_orange: str = "#ED6609"
    ink: str = "#242429"
    muted: str = "#5E5F68"
    canvas: str = "#F7F7F8"
    surface: str = "#FFFFFF"
    subtle: str = "#F0F0F2"
    user_message: str = "#EDEDF0"
    line: str = "#E4E4E8"
    control_border: str = "#8A8B93"
    action: str = "#2E2F34"
    action_hover: str = "#404147"
    action_pressed: str = "#222328"
    on_action: str = "#FFFFFF"
    selected: str = "#E6E6EA"
    focus: str = "#686A75"
    link: str = "#46536B"
    button_neutral: str = "#EFEFF1"
    button_neutral_hover: str = "#E8E8EC"
    button_neutral_pressed: str = "#DEDEE3"
    button_disabled_text: str = "#777882"
    disabled: str = "#EBEBEE"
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


COLORS = _Colors()
GEOMETRY = _Geometry()
WINDOWS_UI_FAMILY = "Segoe UI"
WINDOWS_CJK_FAMILY = "Microsoft YaHei UI"

TextRole = Literal["title", "heading", "body", "caption"]
ButtonRole = Literal["primary", "secondary", "quiet", "destructive"]
StatusTone = Literal["neutral", "info", "success", "warning", "error"]
PanelTone = Literal["surface", "subtle", "info", "warning", "error"]

_TYPE = {
    "title": (16.5, QFont.Weight.DemiBold),
    "heading": (12.0, QFont.Weight.DemiBold),
    "body": (10.5, QFont.Weight.Normal),
    "caption": (9.0, QFont.Weight.Normal),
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
}


def _text_font(font: QFont, role: TextRole, *, weight: QFont.Weight | None = None) -> QFont:
    if sys.platform == "win32":
        font.setFamilies([WINDOWS_UI_FAMILY, WINDOWS_CJK_FAMILY])
    points, default_weight = _TYPE[role]
    font.setPointSizeF(points)
    font.setWeight(default_weight if weight is None else weight)
    return font


def configure_application_font(app: QApplication) -> None:
    """Keep Windows fallback families available to style sheets and text documents."""
    if sys.platform == "win32":
        app.setFont(_text_font(app.font(), "body"))


def apply_theme(root: QWidget) -> None:
    """Apply surface colors and body typography to a widget subtree."""
    root.setFont(_text_font(root.font(), "body"))
    palette = root.palette()
    for role, value in (
        (QPalette.ColorRole.Window, COLORS.canvas),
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


def style_text(label: QLabel, role: TextRole = "body") -> None:
    label.setFont(_text_font(label.font(), role))
    palette = label.palette()
    palette.setColor(QPalette.ColorRole.WindowText, QColor(COLORS.muted if role == "caption" else COLORS.ink))
    label.setPalette(palette)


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


def style_event_row(row: QFrame) -> None:
    row.setFrameShape(QFrame.Shape.StyledPanel)
    row.setProperty("xenixDesignEventRow", True)
    row.setStyleSheet(f"""
        QFrame[xenixDesignEventRow="true"] {{
            background-color: transparent;
            border: 0;
            border-bottom: 1px solid {COLORS.line};
        }}
    """)


def style_button(
    button: QPushButton | QToolButton, role: ButtonRole = "secondary", *, compact: bool = False,
) -> None:
    colors = _BUTTONS[role]
    padding = GEOMETRY.micro_gap if compact else GEOMETRY.content_gap
    weight = QFont.Weight.DemiBold if role == "primary" else QFont.Weight.Medium
    button.setFont(_text_font(button.font(), "body", weight=weight))
    if not compact:
        button.setMinimumHeight(max(button.minimumHeight(), GEOMETRY.control_height))
        button.setIconSize(QSize(GEOMETRY.icon_size, GEOMETRY.icon_size))
    selector = "QToolButton" if isinstance(button, QToolButton) else "QPushButton"
    button.setStyleSheet(f"""
        {selector} {{
            background-color: {colors.background};
            color: {colors.text};
            border: 1px solid transparent;
            border-radius: {GEOMETRY.control_radius}px;
            padding: 1px {padding}px;
        }}
        {selector}:hover {{ background-color: {colors.hover}; }}
        {selector}:pressed {{ background-color: {colors.pressed}; }}
        {selector}:checked {{ background-color: {colors.pressed}; }}
        {selector}:focus {{
            border: 2px solid {colors.focus};
            padding: 0 {padding - 1}px;
        }}
        {selector}:disabled {{
            background-color: {COLORS.canvas};
            color: {COLORS.button_disabled_text};
        }}
    """)


def style_combo(combo: QComboBox, *, quiet: bool = False) -> None:
    chevron = package_resource_path("chevron-down.svg").as_posix()
    background = COLORS.subtle if quiet else COLORS.surface
    border = "transparent" if quiet else COLORS.control_border
    combo.setMinimumHeight(max(combo.minimumHeight(), GEOMETRY.control_height))
    combo.setStyleSheet(f"""
        QComboBox {{
            background-color: {background};
            color: {COLORS.ink};
            border: 1px solid {border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 3px 24px 3px {GEOMETRY.control_gap}px;
        }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: right center;
            width: 24px;
            border: 0;
            background: transparent;
        }}
        QComboBox::down-arrow {{
            image: url("{chevron}");
            width: 12px;
            height: 12px;
        }}
        QComboBox:hover {{ background-color: {COLORS.button_neutral_hover}; border-color: {COLORS.control_border}; }}
        QComboBox:focus {{ border-color: {COLORS.focus}; }}
        QComboBox:disabled {{
            background-color: {COLORS.canvas};
            color: {COLORS.button_disabled_text};
            border-color: {COLORS.line};
        }}
        QComboBox QAbstractItemView {{
            background-color: {COLORS.surface};
            color: {COLORS.ink};
            selection-background-color: {COLORS.selected};
            selection-color: {COLORS.ink};
            border: 1px solid {COLORS.line};
        }}
    """)


def style_scrollbar(bar: QScrollBar) -> None:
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


def style_list(view: QListWidget) -> None:
    style_scrollbar(view.verticalScrollBar())
    view.setStyleSheet(f"""
        QListWidget {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: {GEOMETRY.control_radius}px;
            outline: none;
        }}
        QListWidget:focus {{ border-color: {COLORS.focus}; }}
        QListWidget::item {{
            border-radius: {GEOMETRY.control_radius}px;
            padding: 2px {GEOMETRY.micro_gap}px;
        }}
        QListWidget::item:hover {{ background: {COLORS.canvas}; }}
        QListWidget::item:selected {{ background: {COLORS.selected}; color: {COLORS.ink}; }}
    """)


def style_menu(menu: QMenu) -> None:
    menu.setStyleSheet(f"""
        QMenu {{
            background: {COLORS.surface};
            color: {COLORS.ink};
            border: 1px solid {COLORS.line};
            padding: {GEOMETRY.micro_gap}px;
        }}
        QMenu::item {{
            padding: {GEOMETRY.micro_gap}px {GEOMETRY.content_gap}px;
            border-radius: {GEOMETRY.control_radius}px;
        }}
        QMenu::item:selected {{ background: {COLORS.selected}; }}
        QMenu::item:disabled {{ color: {COLORS.button_disabled_text}; }}
    """)


def style_table(table: QTableWidget) -> None:
    table.setShowGrid(False)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    style_scrollbar(table.verticalScrollBar())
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
            border-bottom: 1px solid {COLORS.line};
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
        QTabBar::tab:selected {{ color: {COLORS.ink}; border-bottom-color: {COLORS.action}; }}
        QTabBar::tab:focus {{ border-top-color: {COLORS.focus}; }}
    """)


def style_input(editor: QLineEdit | QPlainTextEdit | QSpinBox | QKeySequenceEdit, *, invalid: bool = False) -> None:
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
    border = COLORS.error if invalid else COLORS.control_border
    focus = COLORS.error if invalid else COLORS.focus
    style = f"""
        {selector} {{
            background-color: {COLORS.surface};
            color: {COLORS.ink};
            border: 1px solid {border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: {GEOMETRY.micro_gap + 1}px {GEOMETRY.control_gap + 1}px;
        }}
        {selector}:focus {{
            border: 2px solid {focus};
            padding: {GEOMETRY.micro_gap}px {GEOMETRY.control_gap}px;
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
