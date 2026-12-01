"""Consumer sign-in and account actions over the configured HTTPS endpoint."""

from collections.abc import Callable
import json

from pydantic import ValidationError
from PySide6.QtCore import QEvent, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..consumer import AccountSession, ConsumerAccount, ConsumerCheckout, ConsumerSession, ConsumerToken
from .design import apply_theme, style_button, style_input, style_text


class ConsumerAccountDialog(QDialog):
    def __init__(self, session: ConsumerSession, parent: QWidget) -> None:
        super().__init__(parent)
        self._session = session
        self._network = QNetworkAccessManager(self)
        self._reply: QNetworkReply | None = None
        self.setMinimumWidth(460)
        apply_theme(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        self._form = QWidget(self)
        form = QFormLayout(self._form)
        self._email = QLineEdit(self._form)
        self._password = QLineEdit(self._form)
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._invite = QLineEdit(self._form)
        self._invite.setEchoMode(QLineEdit.EchoMode.Password)
        self._email_label = QLabel(self._form)
        self._password_label = QLabel(self._form)
        self._invite_label = QLabel(self._form)
        for label, control in (
            (self._email_label, self._email), (self._password_label, self._password), (self._invite_label, self._invite),
        ):
            style_input(control)
            label.setBuddy(control)
            form.addRow(label, control)
        auth_actions = QHBoxLayout()
        self._register = QPushButton(self._form)
        self._sign_in = QPushButton(self._form)
        style_button(self._register, "secondary")
        style_button(self._sign_in, "primary")
        self._register.clicked.connect(lambda: self._authenticate("register"))
        self._sign_in.clicked.connect(lambda: self._authenticate("login"))
        self._sign_in.setDefault(True)
        self._password.returnPressed.connect(self._sign_in.click)
        auth_actions.addStretch(1)
        auth_actions.addWidget(self._register)
        auth_actions.addWidget(self._sign_in)
        form.addRow(auth_actions)
        layout.addWidget(self._form)

        self._summary = QWidget(self)
        summary = QVBoxLayout(self._summary)
        summary.setContentsMargins(0, 0, 0, 0)
        self._details = QLabel(self._summary)
        self._details.setTextFormat(Qt.TextFormat.PlainText)
        self._details.setWordWrap(True)
        style_text(self._details, "body")
        summary.addWidget(self._details)
        billing = QHBoxLayout()
        self._topup = QPushButton(self._summary)
        self._subscribe = QPushButton(self._summary)
        self._portal = QPushButton(self._summary)
        self._topup.clicked.connect(lambda: self._checkout("topup"))
        self._subscribe.clicked.connect(lambda: self._checkout("subscription"))
        self._portal.clicked.connect(lambda: self._billing("portal"))
        for button in (self._topup, self._subscribe, self._portal):
            style_button(button, "secondary")
            billing.addWidget(button)
        summary.addLayout(billing)
        account_actions = QHBoxLayout()
        self._refresh = QPushButton(self._summary)
        self._sign_out = QPushButton(self._summary)
        self._refresh.clicked.connect(self._refresh_account)
        self._sign_out.clicked.connect(self._sign_out_account)
        for button in (self._refresh, self._sign_out):
            style_button(button, "quiet")
            account_actions.addWidget(button)
        account_actions.addStretch(1)
        summary.addLayout(account_actions)
        layout.addWidget(self._summary)

        self._message = QLabel(self)
        self._message.setTextFormat(Qt.TextFormat.PlainText)
        self._message.setWordWrap(True)
        style_text(self._message, "caption")
        layout.addWidget(self._message)
        self.retranslate_ui()
        if self._session.active:
            self._refresh_account()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Xenix account"))
        self._email_label.setText(self.tr("Email"))
        self._password_label.setText(self.tr("Password"))
        self._invite_label.setText(self.tr("Invitation code"))
        self._register.setText(self.tr("Create account"))
        self._sign_in.setText(self.tr("Sign in"))
        self._topup.setText(self.tr("Buy credits"))
        self._subscribe.setText(self.tr("Subscribe"))
        self._portal.setText(self.tr("Manage subscription"))
        self._refresh.setText(self.tr("Refresh balance"))
        self._sign_out.setText(self.tr("Sign out"))
        self._update_summary()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def done(self, result: int) -> None:
        if self._reply is not None:
            self._reply.finished.disconnect()
            self._reply.abort()
            self._reply.deleteLater()
            self._reply = None
        self._password.clear()
        self._invite.clear()
        super().done(result)

    def _update_summary(self) -> None:
        active = self._session.active
        self._form.setVisible(active is None)
        self._summary.setVisible(active is not None)
        if active is None:
            return
        account = active.account
        lines = [account.email, self.tr("Credits remaining: {credits}").format(credits=account.credits)]
        if account.subscription:
            lines.append(self.tr("Subscription active"))
        if not account.chat:
            lines.append(self.tr("The model service is currently unavailable."))
        self._details.setText("\n".join(lines))
        self._topup.setVisible(account.billing)
        self._subscribe.setVisible(account.billing and not account.subscription)
        self._portal.setVisible(account.billingPortal)

    def _authenticate(self, operation: str) -> None:
        payload = {"email": self._email.text(), "password": self._password.text()}
        if operation == "register":
            payload["inviteCode"] = self._invite.text()
        self._request(
            f"auth/{operation}", payload,
            lambda body: self._load_account(ConsumerToken.model_validate_json(body).token),
        )

    def _refresh_account(self) -> None:
        if self._session.active:
            self._load_account(self._session.active.token)

    def _load_account(self, token: str) -> None:
        def apply(body: bytes) -> None:
            self._session.active = AccountSession(ConsumerAccount.model_validate_json(body), token)
            self._password.clear()
            self._invite.clear()
            self._update_summary()

        self._request("me", None, apply, token=token)

    def _sign_out_account(self) -> None:
        def clear(_body: bytes) -> None:
            self._session.active = None
            self._update_summary()

        active = self._session.active
        if active:
            self._request("auth/session", None, clear, token=active.token, delete=True)

    def _checkout(self, kind: str) -> None:
        self._billing("checkout", {"kind": kind})

    def _billing(self, action: str, payload: dict[str, str] | None = None) -> None:
        def open_page(body: bytes) -> None:
            url = QUrl(ConsumerCheckout.model_validate_json(body).url)
            if url.scheme() != "https" or not url.host() or not QDesktopServices.openUrl(url):
                self._message.setText(self.tr("Unable to open the billing page."))

        active = self._session.active
        if active:
            self._request(f"billing/{action}", payload or {}, open_page, token=active.token)

    def _request(
        self,
        path: str,
        payload: dict[str, str] | None,
        on_success: Callable[[bytes], None],
        *,
        token: str = "",
        delete: bool = False,
    ) -> None:
        request = QNetworkRequest(QUrl(f"{self._session.api_url}/v1/{path}"))
        request.setTransferTimeout(15_000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if token:
            request.setRawHeader(b"Authorization", f"Bearer {token}".encode())
        if delete:
            reply = self._network.deleteResource(request)
        elif payload is not None:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            reply = self._network.post(request, json.dumps(payload).encode())
        else:
            reply = self._network.get(request)
        self._reply = reply
        self._message.clear()
        self._form.setEnabled(False)
        self._summary.setEnabled(False)

        def finished() -> None:
            self._reply = None
            self._form.setEnabled(True)
            self._summary.setEnabled(True)
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            body = bytes(reply.readAll())
            reply.deleteLater()
            if status in (200, 201, 204):
                try:
                    on_success(body)
                except ValidationError:
                    self._message.setText(self.tr("The account service returned an invalid response."))
            elif status == 401 and token:
                self._session.active = None
                self._update_summary()
                self._message.setText(self.tr("Your session has expired. Sign in again."))
            else:
                messages = {
                    400: self.tr("Check your email and use a password of at least 12 characters."),
                    401: self.tr("The email or password is incorrect."),
                    403: self.tr("A valid invitation code is required."),
                    409: self.tr("An account already uses this email."),
                    429: self.tr("Too many requests. Try again shortly."),
                }
                self._message.setText(messages.get(status, self.tr("The account service is currently unavailable.")))

        reply.finished.connect(finished)
