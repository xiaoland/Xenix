"""Compare a rendered text line with local typography, without a platform-specific golden image."""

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
    assert rows.size, "Expected visible text"
    first = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)[0]
    line = ink[first]
    columns = np.flatnonzero(line.max(axis=0) > 0.25)
    box = line[:, columns[0]:columns[-1] + 1]
    return box.shape[0], box.shape[1], float(box.mean())


def assert_readable_name(image: QImage, text: str) -> None:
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
    assert height >= body_height and width >= body_width, (text, height, width, body_height, body_width)
    # Some platforms map both weights to one face. Only judge crowding if the references distinguish them.
    if heavy > regular:
        assert density <= (regular + heavy) / 2, (text, density, regular, heavy)
