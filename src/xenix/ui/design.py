"""Opt-in visual styles for Xenix Qt Widgets."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPaintEvent, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QFrame,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyleFactory,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStylePainter,
    QTabBar,
    QTabWidget,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..resources import package_resource_path
from .design_tokens import COLORS as COLORS
from .design_tokens import GEOMETRY as GEOMETRY
from .motion import reveal


WINDOWS_UI_FAMILY = "Segoe UI"
WINDOWS_CJK_FAMILY = "Microsoft YaHei UI"

TextRole = Literal["title", "heading", "body", "caption"]
ButtonRole = Literal["primary", "secondary", "tonal", "quiet", "destructive", "navigation", "field", "row"]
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
    disabled: str = COLORS.canvas


_BUTTONS = {
    "primary": _ButtonColors(
        COLORS.action, COLORS.on_action, COLORS.action_hover,
        COLORS.action_pressed, COLORS.control_border, disabled=COLORS.subtle,
    ),
    # The resting fill of compact pickers, for actions that sit in a row with them.
    "tonal": _ButtonColors(
        COLORS.subtle, COLORS.ink, COLORS.button_neutral_hover, COLORS.button_neutral_pressed, COLORS.focus,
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


class _WheelNeedsFocus(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel or not isinstance(watched, QWidget) or watched.hasFocus():
            return False
        event.ignore()
        return True


def text_font(font: QFont, role: TextRole, *, weight: QFont.Weight | None = None) -> QFont:
    if sys.platform == "win32":
        font.setFamilies([WINDOWS_UI_FAMILY, WINDOWS_CJK_FAMILY])
    points, default_weight = _TYPE[role]
    # Cocoa maps one point to one logical pixel. Match the 96 dpi design grid.
    font.setPointSizeF(points * 96 / 72 if QGuiApplication.platformName() == "cocoa" else points)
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


def configure_application_theme(app: QApplication) -> None:
    """Theme every window once, so popups, menus and dialogs share it."""
    if sys.platform == "win32":
        # Keep Windows fallback families available to style sheets and text documents.
        app.setFont(text_font(app.font(), "body"))
    # One Qt style on every platform: the palette and the few style sheets below then look the same
    # on Windows and macOS, instead of mixing each platform's controls with Xenix's flat ones.
    app.setStyle(QStyleFactory.create("Fusion"))
    # Native menus and title bars must not turn dark around the light palette.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    palette = app.palette()
    for role, value in (
        (QPalette.ColorRole.Window, COLORS.canvas),
        (QPalette.ColorRole.Base, COLORS.surface),
        (QPalette.ColorRole.AlternateBase, COLORS.canvas),
        (QPalette.ColorRole.WindowText, COLORS.ink),
        (QPalette.ColorRole.Text, COLORS.ink),
        (QPalette.ColorRole.Button, COLORS.surface),
        (QPalette.ColorRole.ButtonText, COLORS.ink),
        (QPalette.ColorRole.ToolTipBase, COLORS.surface),
        (QPalette.ColorRole.ToolTipText, COLORS.ink),
        (QPalette.ColorRole.PlaceholderText, COLORS.muted),
        (QPalette.ColorRole.Highlight, COLORS.selected),
        (QPalette.ColorRole.HighlightedText, COLORS.ink),
        (QPalette.ColorRole.Accent, COLORS.action),
        (QPalette.ColorRole.Link, COLORS.link),
    ):
        palette.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(COLORS.muted))
    app.setPalette(palette)
    app.setStyleSheet(_application_style_sheet())


def _application_style_sheet() -> str:
    """Stock dialogs, menus, indicators and scroll bars; product widgets refine this through `design.py` helpers."""
    check = package_resource_path("check-mark.svg").as_posix()
    chevron = package_resource_path("chevron-right.svg").as_posix()
    plain, primary = _BUTTONS["secondary"], _BUTTONS["primary"]
    return f"""
        QPushButton {{
            background-color: {plain.background};
            color: {plain.text};
            border: 1px solid {plain.border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 1px {GEOMETRY.content_gap}px;
            min-height: {GEOMETRY.control_height - 4}px;
        }}
        QPushButton:hover {{ background-color: {plain.hover}; }}
        QPushButton:pressed {{ background-color: {plain.pressed}; }}
        QPushButton:default {{
            background-color: {primary.background};
            color: {primary.text};
            border-color: {primary.border};
        }}
        QPushButton:default:hover {{ background-color: {primary.hover}; }}
        QPushButton:default:pressed {{ background-color: {primary.pressed}; }}
        QPushButton:focus {{ border: 2px solid {plain.focus}; padding: 0 {GEOMETRY.content_gap - 1}px; }}
        QPushButton:disabled {{ background-color: {COLORS.canvas}; color: {COLORS.button_disabled_text}; }}
        QMenu {{
            background: {COLORS.surface};
            color: {COLORS.ink};
            border: 1px solid {COLORS.line};
            padding: {GEOMETRY.micro_gap}px;
        }}
        QMenu::item {{
            padding: {GEOMETRY.micro_gap}px {GEOMETRY.content_gap + GEOMETRY.control_gap}px
                {GEOMETRY.micro_gap}px {GEOMETRY.content_gap}px;
            border-radius: {GEOMETRY.control_radius}px;
        }}
        QMenu::item:selected {{ background: {COLORS.selected}; }}
        QMenu::item:disabled {{ color: {COLORS.button_disabled_text}; }}
        QMenu::separator {{ height: 1px; background: {COLORS.line}; margin: {GEOMETRY.micro_gap}px {GEOMETRY.control_gap}px; }}
        QMenu::right-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; margin-right: {GEOMETRY.micro_gap}px; }}
        QCheckBox {{ spacing: {GEOMETRY.control_gap}px; }}
        QCheckBox::indicator {{
            width: 14px; height: 14px;
            background: {COLORS.surface};
            border: 1px solid {COLORS.control_border};
            border-radius: 4px;
        }}
        QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {COLORS.focus}; }}
        QCheckBox::indicator:checked {{ background: {COLORS.action}; border-color: {COLORS.action}; image: url("{check}"); }}
        QCheckBox::indicator:disabled {{ background: {COLORS.canvas}; border-color: {COLORS.line}; }}
        QCheckBox::indicator:checked:disabled {{ background: {COLORS.control_border}; }}
        QSlider::groove:horizontal {{ height: 4px; background: {COLORS.line}; border-radius: 2px; }}
        QSlider::sub-page:horizontal {{ background: {COLORS.ink}; border-radius: 2px; }}
        QSlider::handle:horizontal {{
            width: 14px; margin: -6px 0; border-radius: 8px;
            background: {COLORS.surface}; border: 1px solid {COLORS.control_border};
        }}
        QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {{ border: 2px solid {COLORS.focus}; }}
        QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
        QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
        QScrollBar::handle {{ background: {COLORS.control_stroke}; border-radius: 3px; margin: 2px; }}
        QScrollBar::handle:vertical {{ min-height: 32px; }}
        QScrollBar::handle:horizontal {{ min-width: 32px; }}
        QScrollBar::handle:hover, QScrollBar::handle:pressed {{ background: {COLORS.control_border}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
    """


def apply_theme(root: QWidget, *, background: str = COLORS.canvas) -> None:
    """Apply a surface color and body typography to a widget subtree."""
    root.setFont(text_font(root.font(), "body"))
    palette = root.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(background))
    root.setPalette(palette)
    root.setAutoFillBackground(True)


def style_text(widget: QWidget, role: TextRole = "body") -> None:
    widget.setFont(text_font(widget.font(), role))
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
    hover = colors.hover if interaction_fill else colors.background
    pressed = colors.pressed if interaction_fill else colors.background
    padding = GEOMETRY.micro_gap if compact else GEOMETRY.content_gap
    button.setFont(text_font(button.font(), "body", weight=QFont.Weight.Normal))
    if not compact:
        button.setMinimumHeight(max(button.minimumHeight(), GEOMETRY.control_height))
        button.setIconSize(QSize(GEOMETRY.icon_size, GEOMETRY.icon_size))
    # Clicking leaves focus where it was, as native macOS buttons do, so :focus marks keyboard focus only.
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    selector = "QToolButton" if isinstance(button, QToolButton) else "QPushButton"
    alignment = "text-align: left;" if align_left or role == "navigation" else ""
    button.setStyleSheet(f"""
        {selector} {{
            background-color: {colors.background};
            color: {colors.text};
            border: 1px solid {colors.border};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 1px {padding}px;
            {alignment}
        }}
        {selector}:hover {{ background-color: {hover}; }}
        {selector}:pressed, {selector}:checked {{ background-color: {pressed}; }}
        {selector}:focus {{ border: 2px solid {colors.focus}; padding: 0 {padding - 1}px; }}
        {selector}:disabled {{
            background-color: {colors.disabled};
            color: {COLORS.button_disabled_text};
        }}
    """)


def style_form(form: QFormLayout) -> None:
    """Left-aligned forms with growing fields and room between rows."""
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setVerticalSpacing(GEOMETRY.content_gap)


def style_progress_bar(bar: QProgressBar) -> None:
    """Fill bars with the action ink rather than the palette's light selection grey."""
    palette = bar.palette()
    palette.setColor(QPalette.ColorRole.Highlight, QColor(COLORS.action))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(COLORS.on_action))
    bar.setPalette(palette)


def _combo_field_width(combo: QComboBox, option: QStyleOptionComboBox) -> int:
    field = combo.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo,
    )
    icon_width = 0 if option.currentIcon.isNull() else option.iconSize.width() + 4
    return field.width() - icon_width


class _ElidingCombo(QComboBox):
    """Stock painting; only the current text is elided, where styles would clip it under the arrow."""

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        room = _combo_field_width(self, option)
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.TextElideMode.ElideRight, room)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


def new_combo(parent: QWidget | None = None, *, compact: bool = False) -> QComboBox:
    """A stock combo box that leaves the wheel to its scrolling page until it has focus."""
    combo = _ElidingCombo(parent)
    combo.setMinimumHeight(GEOMETRY.control_height)
    background = COLORS.subtle if compact else COLORS.surface
    border = "transparent" if compact else COLORS.control_stroke
    baseline = "transparent" if compact else COLORS.control_border
    chevron = package_resource_path("chevron-down.svg").as_posix()
    combo.setStyleSheet(f"""
        QComboBox {{
            background-color: {background};
            color: {COLORS.ink};
            border: 1px solid {border};
            border-bottom-color: {baseline};
            border-radius: {GEOMETRY.control_radius}px;
            padding: 3px 0 3px {GEOMETRY.control_gap}px;
        }}
        QComboBox::drop-down {{
            subcontrol-origin: padding; subcontrol-position: right center;
            width: 26px; border: 0; background: transparent;
        }}
        QComboBox::down-arrow {{ image: url("{chevron}"); width: 10px; height: 10px; }}
        QComboBox:hover {{
            background-color: {COLORS.button_neutral_hover if compact else COLORS.subtle};
            border-bottom-color: {COLORS.control_border};
        }}
        QComboBox:focus {{ border-color: {COLORS.focus}; }}
        QComboBox:on {{ background-color: {COLORS.button_neutral_pressed}; }}
        QComboBox:disabled {{
            background-color: {COLORS.canvas}; color: {COLORS.button_disabled_text}; border-color: {COLORS.line};
        }}
        QComboBoxPrivateContainer {{ background: {COLORS.surface}; border: 1px solid {COLORS.line}; }}
        QComboBox QAbstractItemView {{
            background: {COLORS.surface}; color: {COLORS.ink};
            border: 0; padding: {GEOMETRY.micro_gap}px; outline: 0;
        }}
        QComboBox QAbstractItemView::item {{ min-height: 26px; padding: 0 {GEOMETRY.micro_gap}px; border-radius: {GEOMETRY.control_radius}px; }}
        QComboBox QAbstractItemView::item:selected {{ background: {COLORS.selected}; color: {COLORS.ink}; border: 0; }}
    """)
    # The stock item delegate follows the item rules above; the combo's default one draws a focus frame instead.
    combo.setItemDelegate(QStyledItemDelegate(combo))
    combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    combo.installEventFilter(_WheelNeedsFocus(combo))
    return combo


def fit_combo(combo: QComboBox, minimum: int, maximum: int) -> None:
    """Bound the field to its longest choice without widening the composer."""
    # Qt's size hint can underestimate the space taken by the styled drop-down arrow.
    combo.ensurePolished()
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    option.rect.setWidth(maximum)
    margins = maximum - _combo_field_width(combo, option)
    metrics = combo.fontMetrics()
    widths = (metrics.size(Qt.TextFlag.TextSingleLine, combo.itemText(i)).width() for i in range(combo.count()))
    longest = max(widths, default=0)
    combo.setFixedWidth(max(minimum, min(maximum, longest + margins)))
    combo.view().setMinimumWidth(min(360, combo.view().sizeHintForColumn(0)))


def style_list(view: QListWidget, *, focus_item: bool = False) -> None:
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


def inspector_page_layout(widget: QWidget, *, inset: bool = False) -> QVBoxLayout:
    layout = QVBoxLayout(widget)
    padding = GEOMETRY.panel_padding if inset else 0
    layout.setContentsMargins(padding, GEOMETRY.control_gap if inset else 0, padding, padding)
    layout.setSpacing(GEOMETRY.control_gap)
    return layout


def style_inspector_list(table: QTableWidget) -> None:
    table.setShowGrid(False)
    table.setStyleSheet(f"""
        QTableWidget {{
            background: transparent;
            color: {COLORS.ink};
            border: 0;
            selection-background-color: {COLORS.selected};
            selection-color: {COLORS.ink};
        }}
        QTableWidget::item {{
            padding: 0 {GEOMETRY.micro_gap}px;
            border-bottom: 1px solid {COLORS.line};
        }}
        QTableWidget::item:hover {{ background: {COLORS.button_neutral}; }}
        QTableWidget::item:focus {{ border-bottom-color: {COLORS.focus}; }}
    """)


def style_table(table: QTableWidget) -> None:
    table.setShowGrid(False)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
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
    tabs.setDocumentMode(True)
    tabs.tabBar().setExpanding(False)
    tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
    style_tab_bar(tabs.tabBar())
    tabs.currentChanged.connect(lambda: reveal(tabs.currentWidget()))
    tabs.setStyleSheet(f"""
        QTabWidget::pane {{ border: 0; background: {COLORS.canvas}; }}
        QTabWidget::tab-bar {{ alignment: left; }}
    """)


def style_tab_bar(bar: QTabBar) -> None:
    bar.setStyleSheet(f"""
        QTabBar {{ qproperty-drawBase: 0; }}
        QTabBar::tab {{
            color: {COLORS.muted};
            background: transparent;
            border: 0;
            border-bottom: 2px solid transparent;
            padding: {GEOMETRY.control_gap - 2}px {GEOMETRY.content_gap}px {GEOMETRY.control_gap}px;
        }}
        QTabBar::tab:hover {{ background: {COLORS.subtle}; }}
        QTabBar::tab:selected {{ color: {COLORS.ink}; border-bottom-color: {COLORS.action}; }}
    """)


def style_input(
    editor: QLineEdit | QPlainTextEdit | QSpinBox | QKeySequenceEdit, *, invalid: bool = False,
) -> None:
    if not isinstance(editor, QPlainTextEdit):
        editor.setMinimumHeight(max(editor.minimumHeight(), GEOMETRY.control_height))
    if isinstance(editor, QKeySequenceEdit):
        selector = "QKeySequenceEdit QLineEdit"
    else:
        selector = "QPlainTextEdit" if isinstance(editor, QPlainTextEdit) else (
            "QSpinBox" if isinstance(editor, QSpinBox) else "QLineEdit"
        )
    style = _field_style(selector, invalid=invalid)
    if isinstance(editor, QSpinBox):
        up = package_resource_path("chevron-up.svg").as_posix()
        down = package_resource_path("chevron-down.svg").as_posix()
        style += f"""
            QSpinBox {{ padding-right: 24px; }}
            QSpinBox::up-button, QSpinBox::down-button {{
                subcontrol-origin: border; width: 24px; border: 0; background: transparent;
            }}
            QSpinBox::up-button {{ subcontrol-position: top right; }}
            QSpinBox::down-button {{ subcontrol-position: bottom right; }}
            QSpinBox::up-arrow {{ image: url("{up}"); width: 10px; height: 10px; }}
            QSpinBox::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
            QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {COLORS.subtle}; }}
        """
    editor.setStyleSheet(style)


def _field_style(selector: str, *, invalid: bool = False) -> str:
    # Light sides keep the page calm; the darker baseline keeps a 3:1 boundary.
    border = COLORS.error if invalid else COLORS.control_stroke
    baseline = COLORS.error if invalid else COLORS.control_border
    focus = COLORS.error if invalid else COLORS.focus
    return f"""
        {selector} {{
            background-color: {COLORS.surface};
            color: {COLORS.ink};
            selection-background-color: {COLORS.selected};
            selection-color: {COLORS.ink};
            border: 1px solid {border};
            border-bottom-color: {baseline};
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


def separator() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Plain)
    palette = line.palette()
    palette.setColor(QPalette.ColorRole.WindowText, QColor(COLORS.line))
    line.setPalette(palette)
    return line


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
