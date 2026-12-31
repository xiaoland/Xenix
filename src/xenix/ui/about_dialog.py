"""About dialog: runtime locations, version, build identity, and update entry."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..build_info import BUILD_COMMIT, BUILD_COMMIT_DISPLAY, WEBSITE_URL
from ..config import AppPaths
from ..resources import package_resource_path
from .design import COLORS, apply_theme, style_button, style_form, style_panel, style_text
from .edition_badge import EditionBadge
from .icons import icon
from .motion import reveal


class AboutDialog(QDialog):
    software_update_requested = Signal()

    def __init__(
        self,
        *,
        paths: AppPaths,
        log_path: Path,
        db_path: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        apply_theme(self)
        self._paths = paths
        self._update_operation_active = False

        self.setMinimumWidth(448)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 24, 22, 16)
        layout.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(12)
        brand = QLabel()
        logo = QIcon(str(package_resource_path("logo", "on-light.svg")))
        brand.setPixmap(logo.pixmap(QSize(52, 52), self.devicePixelRatioF()))
        header.addWidget(brand)
        product = QVBoxLayout()
        product.setSpacing(2)
        self._name = QLabel()
        style_text(self._name, "title")
        self._name.setTextFormat(Qt.TextFormat.RichText)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(self._name)
        name_row.addWidget(EditionBadge(self), 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch()
        product.addLayout(name_row)
        self._version = QLabel()
        style_text(self._version, "caption")
        self._version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        product.addWidget(self._version)
        self._website = QLabel()
        style_text(self._website, "caption")
        self._website.setTextFormat(Qt.TextFormat.RichText)
        self._website.setOpenExternalLinks(True)
        self._website.setText(f'<a href="{WEBSITE_URL}">{html.escape(WEBSITE_URL.removeprefix("https://"))}</a>')
        product.addWidget(self._website)
        header.addLayout(product)
        header.addStretch()
        self._check_updates_button = QPushButton()
        style_button(self._check_updates_button)
        self._check_updates_button.clicked.connect(self.software_update_requested.emit)
        header.addWidget(self._check_updates_button)
        layout.addLayout(header)

        self._details_button = QPushButton()
        self._details_button.setAutoDefault(False)
        self._details_button.setCheckable(True)
        self._details_button.setIcon(icon("ph.caret-right"))
        style_button(self._details_button, "quiet", align_left=True)
        layout.addWidget(self._details_button)
        self._details = QFrame()
        style_panel(self._details)
        form = QFormLayout(self._details)
        form.setContentsMargins(12, 12, 12, 12)
        style_form(form)
        self._build_commit_label = QLabel()
        self._app_home_label = QLabel()
        self._state_label = QLabel()
        self._artifacts_label = QLabel()
        self._database_label = QLabel()
        self._current_log_file_label = QLabel()
        for label, text in (
            (self._build_commit_label, BUILD_COMMIT_DISPLAY),
            (self._app_home_label, str(paths.home)),
            (self._state_label, str(paths.state)),
            (self._artifacts_label, str(paths.artifacts)),
            (self._database_label, str(db_path)),
            (self._current_log_file_label, str(log_path)),
        ):
            style_text(label, "caption")
            value = QLineEdit(text)
            value.setFrame(False)
            value.setReadOnly(True)
            value.setCursorPosition(0)
            value.setToolTip(BUILD_COMMIT if label is self._build_commit_label else text)
            label.setBuddy(value)
            form.addRow(label, value)

        self._open_logs_button = QPushButton()
        style_button(self._open_logs_button)
        self._open_logs_button.clicked.connect(self._open_logs_dir)
        form.addRow(self._open_logs_button)
        self._details.hide()
        layout.addWidget(self._details)
        self._details_button.toggled.connect(self._toggle_details)
        self.retranslate_ui()

    def _toggle_details(self, expanded: bool) -> None:
        self._details_button.setIcon(icon("ph.caret-down" if expanded else "ph.caret-right"))
        self._details.setVisible(expanded)
        # Showing the details only adds height; long paths scroll inside their fields.
        width = self.width()
        self.adjustSize()
        self.resize(width, self.height())
        if expanded:
            reveal(self._details)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("About"))
        product = self.tr("Xenix")
        # A localized product name keeps the original Xenix name beside it.
        self._name.setText(
            html.escape(product) if product == "Xenix"
            else f'{html.escape(product)}&nbsp;&nbsp;<span style="color:{COLORS.muted}; font-weight:400;">Xenix</span>'
        )
        self._app_home_label.setText(self.tr("App home"))
        self._state_label.setText(self.tr("State"))
        self._artifacts_label.setText(self.tr("Artifacts"))
        self._database_label.setText(self.tr("Database"))
        self._current_log_file_label.setText(self.tr("Current log file"))
        self._version.setText(self.tr("App version") + "  " + __version__)
        self._details_button.setText(self.tr("Diagnostic information"))
        self._build_commit_label.setText(self.tr("Build commit"))
        self._open_logs_button.setText(self.tr("Open log directory"))
        self._check_updates_button.setText(self.tr("Check for updates"))
        self._website.setToolTip(self.tr("Xenix website"))
        self._website.setAccessibleName(self.tr("Xenix website"))
        self.set_update_operation_active(self._update_operation_active)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def _open_logs_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._paths.logs)))

    def set_update_operation_active(self, active: bool) -> None:
        self._update_operation_active = active
        self._check_updates_button.setEnabled(not active)
