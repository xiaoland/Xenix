"""Links to the service policies for the selected desktop distribution."""

from html import escape

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QLabel

from ..build_info import WEBSITE_URL
from .design import COLORS, style_text


def _link(section: str, text: str) -> str:
    url = escape(WEBSITE_URL.rstrip("/") + "/legal/#" + section)
    return f'<a style="color:{COLORS.link}" href="{url}">{escape(text)}</a>'


def notice_label(*, purchase: bool) -> QLabel:
    label = QLabel()
    style_text(label, "caption")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    label.setOpenExternalLinks(True)
    set_notice(label, purchase=purchase)
    return label


def set_notice(label: QLabel, *, purchase: bool) -> None:
    if purchase:
        first = _link("credits", QCoreApplication.translate("Account", "Purchase terms"))
        second = _link("refund", QCoreApplication.translate("Account", "Refund policy"))
    else:
        first = _link("terms", QCoreApplication.translate("Account", "Terms of service"))
        second = _link("privacy", QCoreApplication.translate("Account", "Privacy notice"))
    label.setText(first + "&emsp;" + second)
