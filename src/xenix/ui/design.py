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
    QFormLayout,
    QFrame,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QStyleFactory,
    QStyledItemDelegate,
    QTableWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..resources import package_resource_path
from .design_tokens import COLORS as COLORS
from .design_tokens import GEOMETRY as GEOMETRY
from .motion import ButtonFill, TabIndicator, reveal
from .scrollbar_style import style_scrollbar as style_scrollbar


WINDOWS_UI_FAMILY = "Segoe UI"
WINDOWS_CJK_FAMILY = "Microsoft YaHei UI"

TextRole = Literal["title", "heading", "body", "caption"]
ButtonRole = Literal["primary", "secondary", "quiet", "destructive", "navigation", "field", "row"]
StatusTone = Literal["neutral", "info", "success", "warning", "error"]
PanelTone = Literal["surface", "subtle", "info", "warning", "error"]

# 13 px body text on the 96 dpi grid keeps desktop density; hierarchy comes from size and color before weight.
_TYPE = {
    "title": (15.0, QFont.Weight.DemiBold),
    "heading": (11.25, QFont.Weight.DemiBold),
    "body": (9.75, QFont.Weight.Normal),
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
    # Sidebar destinations read as list rows: ink text, no resting fill, the list selection color when active.
    "row": _ButtonColors(
        "transparent", COLORS.ink, COLORS.button_neutral_hover, COLORS.selected, COLORS.focus,
    ),
    "field": _ButtonColors(
        COLORS.surface, COLORS.ink, COLORS.subtle, COLORS.button_neutral_hover,
        COLORS.focus, COLORS.control_stroke,
    ),
}


def _text_font(font: QFont, role: TextRole, *, weight: QFont.Weight | None = None) -> QFont:
    if sys.platform == "win32":
        font.setFamilies([WINDOWS_UI_FAMILY, WINDOWS_CJK_FAMILY])
    points, default_weight = _TYPE[role]
    # Cocoa maps one point to one logical pixel. Match the 96 dpi design grid.
    font.setPointSizeF(points * 96 / 72 if sys.platform == "darwin" else points)
    font.setWeight(default_weight if weight is None else weight)
    return font


def rich_text_style_sheet() -> str:
    """Document CSS that keeps Markdown headings below window titles and rules quiet.

    Qt's HTML importer ignores numeric font sizes on headings and only honours the keyword scale
    (medium is 1x, large 1.2x, x-large 1.5x the body size).
    """
    mono = "Cascadia Mono, Consolas, Menlo, monospace"
    return f"""
a {{ color: {COLORS.link}; }}
h1 {{ font-size: large; font-weight: 600; margin-top: 18px; margin-bottom: 6px; }}
h2 {{ font-size: large; font-weight: 600; margin-top: 16px; margin-bottom: 6px; }}
h3, h4, h5, h6 {{ font-size: medium; font-weight: 600; margin-top: 12px; margin-bottom: 4px; }}
p {{ margin-top: 0px; margin-bottom: 8px; }}
li {{ margin-bottom: 2px; }}
hr {{ height: 1px; background-color: {COLORS.line}; border-width: 0px; margin-top: 8px; margin-bottom: 8px; }}
code {{ font-family: {mono}; font-size: 12px; background-color: {COLORS.subtle}; }}
pre {{ font-family: {mono}; font-size: 12px; background-color: {COLORS.subtle}; padding: 8px; }}
th {{ background-color: {COLORS.subtle}; font-weight: 600; }}
""".strip()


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
    button.setFont(_text_font(button.font(), "body", weight=QFont.Weight.Normal))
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


def style_form(form: QFormLayout) -> None:
    """Lay forms out as the Windows styles do; the macOS style centres them and pins fields to their hints."""
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)


def style_progress_bar(bar: QProgressBar) -> None:
    """Fusion paints busy and determinate bars at any height from the palette; native macOS bars do not shrink."""
    style = QStyleFactory.create("Fusion")
    style.setParent(bar)
    bar.setStyle(style)
    palette = bar.palette()
    palette.setColor(QPalette.ColorRole.Highlight, QColor(COLORS.action))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(COLORS.on_action))
    bar.setPalette(palette)


def style_combo(combo: QComboBox, *, compact: bool = False) -> None:
    background = COLORS.subtle if compact else COLORS.surface
    border = "transparent" if compact else COLORS.control_stroke
    baseline = "transparent" if compact else COLORS.control_border
    combo.setMinimumHeight(max(combo.minimumHeight(), GEOMETRY.control_height))
    combo.setStyleSheet(f"""
        QComboBox {{
            background-color: {background};
            color: {COLORS.ink};
            border: 1px solid {border};
            border-bottom-color: {baseline};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 3px 0 3px {GEOMETRY.control_gap}px;        }}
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
        QComboBox:hover {{
            background-color: {COLORS.button_neutral_hover if compact else COLORS.subtle};
            border-color: {COLORS.control_border if compact else COLORS.control_stroke};
            border-bottom-color: {COLORS.control_border};
        }}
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
        QListWidget::item:hover {{ background: {COLORS.button_neutral_hover}; }}
        QListWidget::item:selected {{ background: {COLORS.selected}; color: {COLORS.ink}; }}
        {focus_outline}
    """)


def style_menu(menu: QMenu, *, submenu_space: bool = False) -> None:
    right_padding = GEOMETRY.content_gap + (GEOMETRY.control_gap if submenu_space else 0)
    chevron = package_resource_path("chevron-right.svg").as_posix()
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
        QMenu::separator {{ height: 1px; background: {COLORS.line}; margin: {GEOMETRY.micro_gap}px {GEOMETRY.control_gap}px; }}
        QMenu::right-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; margin-right: {GEOMETRY.micro_gap}px; }}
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
        QTabWidget::pane {{ border: 0; background: {COLORS.canvas}; }}
        QTabWidget::tab-bar {{ alignment: left; }}
        QTabBar::tab {{
            color: {COLORS.muted};
            background: {COLORS.canvas};
            border-top: 2px solid transparent;
            border-bottom: 2px solid transparent;
            padding: {GEOMETRY.control_gap - 2}px {GEOMETRY.content_gap}px {GEOMETRY.control_gap}px;
        }}
        QTabBar::tab:hover {{ background: {COLORS.subtle}; }}
        QTabBar::tab:selected {{ color: {COLORS.ink}; }}
        QTabBar::tab:focus {{ background: {COLORS.button_neutral}; }}
    """)


def style_slider(slider: QSlider) -> None:
    """Ink track and a plain handle, so the platform accent colour never shows."""
    slider.setStyleSheet(f"""
        QSlider::groove:horizontal {{ height: 4px; background: {COLORS.line}; border-radius: 2px; }}
        QSlider::sub-page:horizontal {{ background: {COLORS.ink}; border-radius: 2px; }}
        QSlider::handle:horizontal {{
            width: 14px; margin: -6px 0; border-radius: 8px;
            background: {COLORS.surface}; border: 1px solid {COLORS.control_border};
        }}
        QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {{ border: 2px solid {COLORS.focus}; }}
        QSlider::sub-page:horizontal:disabled {{ background: {COLORS.control_stroke}; }}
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
    border = COLORS.error if invalid else ("transparent" if embedded else COLORS.control_stroke)
    # Fluent-style edge: light sides keep the page calm, the darker baseline keeps the 3:1 boundary.
    baseline = COLORS.error if invalid else ("transparent" if embedded else COLORS.control_border)
    focus = COLORS.error if invalid else COLORS.focus
    background = "transparent" if embedded else COLORS.surface
    top_padding = 1 if embedded else GEOMETRY.micro_gap + 1
    focus_top_padding = 0 if embedded else GEOMETRY.micro_gap
    style = f"""
        {selector} {{
            background-color: {background};
            color: {COLORS.ink};
            selection-background-color: {COLORS.selected};
            selection-color: {COLORS.ink};
            border: 1px solid {border};
            border-bottom-color: {baseline};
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
