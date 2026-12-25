"""Opt-in visual styles for Xenix Qt Widgets."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPaintEvent, QPalette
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
    QStyleOptionComboBox,
    QStylePainter,
    QTabWidget,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .design_tokens import COLORS as COLORS
from .design_tokens import GEOMETRY as GEOMETRY
from .motion import reveal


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


class _WheelNeedsFocus(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel or not isinstance(watched, QWidget) or watched.hasFocus():
            return False
        event.ignore()
        return True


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


def configure_application_theme(app: QApplication) -> None:
    """Theme every window once, so popups, menus and dialogs share it."""
    if sys.platform == "win32":
        # Keep Windows fallback families available to style sheets and text documents.
        app.setFont(_text_font(app.font(), "body"))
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


def apply_theme(root: QWidget, *, background: str = COLORS.canvas) -> None:
    """Apply a surface color and body typography to a widget subtree."""
    root.setFont(_text_font(root.font(), "body"))
    palette = root.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(background))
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
    hover = colors.hover if interaction_fill else colors.background
    pressed = colors.pressed if interaction_fill else colors.background
    padding = GEOMETRY.micro_gap if compact else GEOMETRY.content_gap
    button.setFont(_text_font(button.font(), "body", weight=QFont.Weight.Normal))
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


class _ElidingCombo(QComboBox):
    """Stock painting; only the current text is elided, where styles would clip it under the arrow."""

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        field = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self,
        )
        room = field.width() - (option.iconSize.width() + 4 if not option.currentIcon.isNull() else 0)
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.TextElideMode.ElideRight, room)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


def new_combo(parent: QWidget | None = None) -> QComboBox:
    """A stock combo box that leaves the wheel to its scrolling page until it has focus."""
    combo = _ElidingCombo(parent)
    combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    combo.installEventFilter(_WheelNeedsFocus(combo))
    return combo


def fit_combo(combo: QComboBox, minimum: int, maximum: int) -> None:
    """Bound the field to its longest choice without widening the composer."""
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    combo.setFixedWidth(max(minimum, min(maximum, combo.sizeHint().width())))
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
    padding = GEOMETRY.content_gap if inset else 0
    layout.setContentsMargins(padding, 0, padding, padding)
    layout.setSpacing(GEOMETRY.control_gap)
    return layout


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
    # macOS stretches document-mode tabs evenly and elides the longer labels.
    tabs.tabBar().setExpanding(False)
    tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
    tabs.currentChanged.connect(lambda: reveal(tabs.currentWidget()))


def style_input(
    editor: QLineEdit | QPlainTextEdit | QSpinBox | QKeySequenceEdit, *, invalid: bool = False,
) -> None:
    """Keep the native field; only its height and the error edge differ."""
    if not isinstance(editor, QPlainTextEdit):
        editor.setMinimumHeight(max(editor.minimumHeight(), GEOMETRY.control_height))
    if isinstance(editor, QKeySequenceEdit):
        selector = "QKeySequenceEdit QLineEdit"
    else:
        selector = "QPlainTextEdit" if isinstance(editor, QPlainTextEdit) else (
            "QSpinBox" if isinstance(editor, QSpinBox) else "QLineEdit"
        )
    editor.setStyleSheet(f"{selector} {{ border: 1px solid {COLORS.error}; }}" if invalid else "")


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
