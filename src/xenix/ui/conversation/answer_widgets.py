"""Native displays for typed values in a generated reply."""

from __future__ import annotations

from decimal import Decimal
from itertools import pairwise

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QHBoxLayout, QLabel, QProgressBar, QSizePolicy, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..design import COLORS, GEOMETRY, TextRole, style_table, style_text
from ..semantic_identity import identify
from .answer_runtime import Bar, Delta, Metric, Table, Trend


def display(value: int | float | Decimal | str, unit: str = "") -> str:
    if isinstance(value, str):
        text = value
    else:
        number = Decimal(str(value))
        text = str(number) if number.adjusted() < -8 else format(number, ",f")
    return f"{text} {unit}" if unit else text


def plain(text: str, role: TextRole = "body") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    style_text(label, role)
    return label


class Figure(QWidget):
    def __init__(self, node: Metric | Delta | Bar):
        super().__init__()
        identify(self, f"chat.answer.{node.kind}")
        self.setAccessibleName(node.label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GEOMETRY.micro_gap)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        if isinstance(node, Bar):
            reading = f"{display(node.value)} / {display(node.max, node.unit)}"
            summary = QHBoxLayout()
            summary.addWidget(plain(node.label))
            amount = plain(reading)
            amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            summary.addWidget(amount)
            layout.addLayout(summary)
            bar = QProgressBar()
            bar.setAccessibleName(node.label)
            bar.setAccessibleDescription(reading)
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setRange(0, 1000)
            bar.setValue(round(1000 * (node.value / node.max)))
            bar.setStyleSheet(f"""
                QProgressBar {{ background: {COLORS.chrome}; border: 0; border-radius: 3px; }}
                QProgressBar::chunk {{ background: {COLORS.focus}; border-radius: 3px; }}
            """)
            layout.addWidget(bar)
            return
        layout.addWidget(plain(node.label, "caption"))
        if isinstance(node, Delta):
            value = display(node.value, node.unit)
            layout.addWidget(plain(("+" if node.value > 0 else "") + value, "heading"))
            return
        result = plain(display(node.value), "title")
        if not isinstance(node.value, str) or len(node.value) <= 10:
            font = result.font()
            font.setPointSizeF(21)
            result.setFont(font)
        if node.unit:
            line = QHBoxLayout()
            line.setSpacing(GEOMETRY.micro_gap)
            line.addWidget(result)
            line.addWidget(plain(node.unit), 0, Qt.AlignmentFlag.AlignBottom)
            line.addStretch()
            layout.addLayout(line)
        else:
            layout.addWidget(result)
        if node.baseline is not None:
            difference = Decimal(str(node.value)) - Decimal(str(node.baseline))
            base = node.baselineLabel or self.tr("baseline")
            if difference == 0:
                caption = self.tr("Unchanged from {base}")
            elif difference < 0:
                caption = self.tr("{amount} less than {base}")
            else:
                caption = self.tr("{amount} more than {base}")
            comparison = plain(caption.format(base=base, amount=display(abs(difference), node.unit)), "caption")
            if difference < 0:
                comparison.setStyleSheet(f"color: {COLORS.warning}; font-weight: 600")
            layout.addWidget(comparison)
        if node.detail:
            layout.addWidget(plain(node.detail, "caption"))


class _CellDelegate(QStyledItemDelegate):
    def __init__(self, table: AnswerTable, node: Table):
        super().__init__(table)
        self.column = node.barColumn
        self.highlight = node.highlight
        if self.column is not None:
            values = [row[self.column] for row in node.rows]
            self.maximum = max((abs(v) for v in values), default=0)
            self.values = values

    def paint(self, painter, option, index):
        rect = option.rect
        painter.save()
        if index.row() == self.highlight:
            painter.fillRect(rect, QColor(COLORS.subtle))
        if index.column() == self.column and index.row() < len(self.values) and self.maximum:
            bar = rect.adjusted(5, 5, -5, -5)
            value = self.values[index.row()]
            bar.setLeft(bar.right() + 1 - round(bar.width() * abs(value) / self.maximum))
            painter.setBrush(QColor(COLORS.warning_surface if value < 0 else COLORS.chrome))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(bar, 3, 3)
        painter.setPen(QColor(COLORS.line))
        if index.row():
            painter.drawLine(rect.topLeft(), rect.topRight())
        painter.restore()
        super().paint(painter, option, index)


class AnswerTable(QTableWidget):
    row_activated = Signal(int)

    def __init__(self, node: Table):
        super().__init__(len(node.rows) + bool(node.totals), len(node.columns))
        identify(self, "chat.answer.table")
        self.data_rows = len(node.rows)
        self._widths: list[int] = []
        self.setAccessibleName(" · ".join(node.columns))
        style_table(self)
        self.setItemDelegate(_CellDelegate(self, node))
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(max(36, self.fontMetrics().height() + 12))
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        self.setHorizontalHeaderLabels(node.columns)
        for col, name in enumerate(node.columns):
            cells = [row[col] for row in node.rows]
            numeric = bool(cells) and all(not isinstance(v, str) for v in cells)
            align = Qt.AlignmentFlag.AlignRight if numeric else Qt.AlignmentFlag.AlignLeft
            align |= Qt.AlignmentFlag.AlignVCenter
            self.horizontalHeaderItem(col).setTextAlignment(align)
            if node.totals:
                if col in node.totals:
                    cells.append(sum(Decimal(str(v)) for v in cells))
                else:
                    cells.append(self.tr("Total") if col == 0 else "")
            width = header.fontMetrics().horizontalAdvance(name)
            for row, value in enumerate(cells):
                text = display(value)
                item = QTableWidgetItem(text)
                item.setTextAlignment(align)
                if row in (self.data_rows, node.highlight) or col == node.barColumn:
                    font = self.font()
                    font.setBold(True)
                    item.setFont(font)
                if row == self.data_rows:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
                width = max(width, self.fontMetrics().horizontalAdvance(text))
                self.setItem(row, col, item)
            self._widths.append(max(header.minimumSectionSize(), round(width * 1.1) + 24))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        if node.action is not None:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            self.cellClicked.connect(self._choose)
            if node.highlight is not None:
                self.setCurrentCell(node.highlight, 0)
        else:
            self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._fit()

    def _choose(self, row, column):
        if 0 <= row < self.data_rows:
            self.row_activated.emit(row)

    def keyPressEvent(self, event):
        if self.selectionMode() != QAbstractItemView.SelectionMode.NoSelection and event.key() in (
            Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space,
        ):
            self._choose(self.currentRow(), self.currentColumn())
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        required = sum(self._widths)
        available = self.viewport().width()
        extra = max(0, available - required)
        share, rest = divmod(extra, len(self._widths) + 1)
        for col, width in enumerate(self._widths):
            self.setColumnWidth(col, width + share + (share + rest if col == 0 else 0))
        height = self.horizontalHeader().height() + self.verticalHeader().length() + 2 * self.frameWidth()
        if available < required:
            height += self.horizontalScrollBar().sizeHint().height()
        # Scroll inside the table only when that hides more than a row.
        self.setFixedHeight(height if height <= 320 + self.verticalHeader().defaultSectionSize() else 320)


class TrendPlot(QWidget):
    def __init__(self, node: Trend):
        super().__init__()
        identify(self, "chat.answer.trend")
        self.setAccessibleName(node.label)
        self.setAccessibleDescription(", ".join(f"{display(x)} → {display(y)}" for x, y in node.points))
        self.setFixedHeight(118)
        self.node = node

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        points = self.node.points
        start, end = points[0][0], points[-1][0]
        low, high = min(y for x, y in points), max(y for x, y in points)
        metrics = self.fontMetrics()
        label_width = max(metrics.horizontalAdvance(display(y)) for y in (low, high)) + 10
        area = self.rect().adjusted(label_width, 12, -8, -metrics.height() - 10)
        if area.width() <= 0:
            return

        def project(x, y):
            return QPointF(area.left() + (x - start) / (end - start) * area.width(),
                           area.bottom() - (y - low) / (high - low or 1) * area.height())

        painter.setPen(QColor(COLORS.muted))
        for y in sorted({low, high}):
            painter.drawText(0, round(project(start, y).y()) + metrics.ascent() // 2, display(y))
        painter.drawText(area.left(), self.height() - 5, display(start))
        painter.drawText(area.right() - metrics.horizontalAdvance(display(end)), self.height() - 5, display(end))
        painter.setPen(QColor(COLORS.line))
        painter.drawLine(area.bottomLeft(), area.bottomRight())
        painter.setPen(QPen(QColor(COLORS.action), 2))
        cursor = self.node.cursor
        marker = None
        for (x, y), (x2, y2) in pairwise(points):
            a, b = project(x, y), project(x2, y2)
            if self.node.step:
                corner = project(x2, y)
                painter.drawLine(a, corner)
                a = corner
            painter.drawLine(a, b)
            if cursor is not None and x <= cursor <= x2:
                level = y if self.node.step else y + (y2 - y) * ((cursor - x) / (x2 - x))
                marker = b if cursor == x2 else project(cursor, level)
        if marker:
            painter.setPen(QPen(QColor(COLORS.focus), 1, Qt.PenStyle.DashLine))
            painter.drawLine(marker, QPointF(marker.x(), area.bottom()))
            painter.setBrush(QColor(COLORS.action))
            painter.setPen(QPen(QColor(COLORS.surface), 2))
            painter.drawEllipse(marker, 6, 6)
