"""Compare a rendered text line with local typography, without a platform-specific golden image."""

import warnings

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QImage
from PySide6.QtWidgets import QLabel

from xenix.ui.design import TextRole, text_font


def _first_line(image: QImage) -> tuple[int, int, float]:
    gray = image.convertToFormat(QImage.Format.Format_Grayscale8)
    pixels = np.frombuffer(gray.constBits(), dtype=np.uint8).reshape(gray.height(), gray.bytesPerLine())
    pixels = pixels[:, :gray.width()]
    ink = (float(pixels.max()) - pixels) / max(1, int(np.ptp(pixels)))
    # Locate the first continuous band of text above secondary content such as price icons.
    rows = np.flatnonzero(ink.max(axis=1) > 0.25)
    if not rows.size:
        return 0, 0, 0.0
    first = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)[0]
    line = ink[first]
    columns = np.flatnonzero(line.max(axis=0) > 0.25)
    box = line[:, columns[0]:columns[-1] + 1]
    return box.shape[0], box.shape[1], float(box.mean())


def review_name(image: QImage, text: str) -> None:
    """For a plain, single-line name with no adjacent decoration, expect at least body size and regular ink density."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)

    def reference(role: TextRole, weight: QFont.Weight) -> tuple[int, int, float]:
        label.setFont(text_font(label.font(), role, weight=weight))
        label.adjustSize()
        return _first_line(label.grab().toImage())

    height, width, density = _first_line(image)
    body_height, body_width, _ = reference("body", QFont.Weight.Normal)
    _, _, regular = reference("heading", QFont.Weight.Normal)
    _, _, heavy = reference("heading", QFont.Weight.DemiBold)
    # Font rasterization varies. Surface suspicious names for review without blocking delivery.
    crowded = heavy > regular and density > (regular + heavy) / 2
    if height < body_height or width < body_width or crowded:
        warnings.warn(
            f"Review model name {text!r}: rendered {width}×{height} vs body {body_width}×{body_height}, "
            f"ink {density:.1%} (regular {regular:.1%}, semibold {heavy:.1%})",
            stacklevel=2,
        )
