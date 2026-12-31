"""Links to the service policies for the selected desktop distribution."""

from html import escape
from urllib.parse import quote

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QLabel

from ..build_info import SUPPORT_EMAIL, WEBSITE_URL
from .design import COLORS, style_text


def _link(section: str, text: str) -> str:
    url = escape(WEBSITE_URL.rstrip("/") + "/legal/" + ("#support" if section == "support" else section + "/"))
    return f'<a style="color:{COLORS.link}" href="{url}">{escape(text)}</a>'


def support_link(reference: str) -> str:
    title = QCoreApplication.translate("Account", "Contact support")
    if not SUPPORT_EMAIL:
        return _link("support", title)
    subject = f"Xenix {reference}".strip()
    url = f"mailto:{SUPPORT_EMAIL}?subject={quote(subject)}"
    return f'{escape(title)}&nbsp; <a style="color:{COLORS.link}" href="{escape(url)}">{escape(SUPPORT_EMAIL)}</a>'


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
