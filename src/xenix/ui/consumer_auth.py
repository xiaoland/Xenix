"""One challenge at a time for sign-in, linking, and targeted verification."""

from __future__ import annotations

from typing import TYPE_CHECKING

from collections.abc import Callable
from datetime import UTC, datetime
from math import ceil
from time import monotonic

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..consumer import ConsumerSession
from ..consumer_api import inputs, models
from ..consumer_api import operations as api
from ..consumer_credentials import Credential
from ..resources import package_resource_path
from .consumer_notices import notice_label, set_notice
from .design import style_button, style_input, style_text, new_combo
from .icons import icon, wechat_icon
from .motion import reveal
from .semantic_identity import identify

if TYPE_CHECKING:
    from ..consumer_study import ResponseStudy


def confirm_sharing(owner: QWidget, study: ResponseStudy) -> None:
    """A previously saved login never saw the new choice on the sign-in screen."""
    from .dialogs import confirm_action

    share = confirm_action(
        owner, QCoreApplication.translate("Account", "Share questions and answers?"),
        QCoreApplication.translate("Account", "To improve replies, share new questions, final answers and interactions for analysis and human review for 30 days. You can change this in Settings. Either choice lets you continue."),
    )
    save_sharing(owner, study, share)


def save_sharing(owner: QWidget, study: ResponseStudy, share: bool) -> None:
    try:
        study.select(share)
    except OSError as exc:
        from .dialogs import show_message

        show_message("error", owner, QCoreApplication.translate("Account", "Could not save sharing preference on this device"), str(exc))


def account_error(code: str) -> str:
    return {
        "": "",
        "device_required": QCoreApplication.translate("Account", "Device not recognized. Update Xenix or contact support."),
        "device_conflict": QCoreApplication.translate("Account", "This device is linked to another account. Contact support to unlink it."),
        "registration_domain": QCoreApplication.translate("Account", "New accounts cannot use this email domain. Use a phone number or another email."),
        "forbidden": QCoreApplication.translate("Account", "This account does not have access."),
        "invalid_request": QCoreApplication.translate("Account", "Check the information you entered."),
        "invalid_proof": QCoreApplication.translate("Account", "Verification failed. Check your code and try again."),
        "challenge_expired": QCoreApplication.translate("Account", "Verification expired. Request a new code or authorization."),
        "session_invalid": QCoreApplication.translate("Account", "Your session has expired. Sign in again."),
        "identity_conflict": QCoreApplication.translate("Account", "This identity belongs to another account. Contact support if you need help."),
        "last_identity": QCoreApplication.translate("Account", "Keep at least one sign-in method."),
        "reauth_required": QCoreApplication.translate("Account", "Verify your identity again to complete this action."),
        "denied": QCoreApplication.translate("Account", "WeChat authorization was denied."),
        "cancelled": QCoreApplication.translate("Account", "WeChat authorization was cancelled."),
        "rate_limited": QCoreApplication.translate("Account", "Too many requests. Try again shortly."),
        "delivery_unavailable": QCoreApplication.translate("Account", "Could not send a code. Try again later."),
        "identity_provider_unavailable": QCoreApplication.translate("Account", "WeChat is unavailable. Try again later."),
        "offline": QCoreApplication.translate("Account", "Connection failed. Check your network and try again."),
        "invalid_response": QCoreApplication.translate("Account", "The account service returned an invalid response."),
        "not_found": QCoreApplication.translate("Account", "Record not found. Refresh and try again."),
        "invalid_cursor": QCoreApplication.translate("Account", "The list changed. Refresh to see the latest records."),
        "quote_changed": QCoreApplication.translate("Account", "The price or terms changed. Refresh and review the new offer before buying."),
        "channel_unavailable": QCoreApplication.translate("Account", "Payment is unavailable. Try again later."),
        "order_state_conflict": QCoreApplication.translate("Account", "The order changed. Refresh to check its status."),
        "idempotency_conflict": QCoreApplication.translate("Account", "Order conflict. Check Orders before buying again."),
        "credentials_unavailable": QCoreApplication.translate("Account", "Could not keep you signed in on this device. Sign in again next time."),
        "credentials_clear_failed": QCoreApplication.translate("Account", "Could not remove the saved sign-in information. Revoke this session on another device."),
        "restore_failed": QCoreApplication.translate("Account", "Could not verify the saved session. Check the connection and retry."),
        "signout_offline": QCoreApplication.translate("Account", "Signed out locally. The server session may stay active until it expires. Revoke it on another signed-in device."),
    }.get(code, QCoreApplication.translate("Account", "Account service unavailable. Try again later."))


def identity_icon(kind: str) -> QIcon:
    if kind == "wechat":
        return wechat_icon()
    return icon("ph.envelope-simple" if kind == "email" else "ph.device-mobile")


def identity_label(identity: models.IdentityResponse) -> str:
    # WeChat has no user-facing identifier. Localize the provider name here.
    if identity.kind == "wechat":
        return QCoreApplication.translate("Account", "WeChat")
    return identity.label


type ReauthScope = inputs.UnlinkIdentityRequest | inputs.RevokeSessionRequest | inputs.RevokeAllSessionsRequest


class ConsumerAuth(QWidget):
    def __init__(self, session: ConsumerSession, on_done: Callable[[], None], parent: QWidget) -> None:
        super().__init__(parent)
        self.session = session
        self.on_done = on_done
        self.scope: ReauthScope | None = None
        self._description: Callable[[], str] | None = None
        self.challenge: models.ChallengeResponse | None = None
        self.identities: list[models.IdentityResponse] = []
        self._reply: QNetworkReply | None = None
        self._retry_at = 0.0
        self._poll = QTimer(self)
        self._poll.setSingleShot(True)
        self._poll.timeout.connect(self.verify)
        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._tick)
        self._wechat = False
        self._prompt = ""
        self._error = ""
        self.setMinimumWidth(320)
        self.setMaximumWidth(360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        self.brand = QLabel()
        self._logo = QIcon(str(package_resource_path("app-icon.svg")))
        heading.addWidget(self.brand)
        self.title = QLabel()
        style_text(self.title, "title")
        heading.addWidget(self.title, 1)
        layout.addLayout(heading)
        self.info = QLabel()
        self.feedback = QLabel()
        for label in (self.info, self.feedback):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            style_text(label, "caption")
            layout.addWidget(label)

        self.method = identify(new_combo(), "account.method")
        layout.addWidget(self.method)
        self.address = identify(QLineEdit(), "account.address")
        self.code = identify(QLineEdit(), "account.code")
        self.code.setMaxLength(6)
        self.password = identify(QLineEdit(), "account.legacy-password")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        for editor in (self.address, self.password):
            style_input(editor)
            layout.addWidget(editor)
        code_row = QHBoxLayout()
        style_input(self.code)
        code_row.addWidget(self.code, 1)
        self.resend = identify(QPushButton(), "account.resend")
        self.resend.setAutoDefault(False)
        style_button(self.resend, "quiet", compact=True)
        code_row.addWidget(self.resend)
        layout.addLayout(code_row)
        self.remember = identify(QCheckBox(), "account.remember")
        self.remember.setChecked(session.credentials is not None)
        layout.addWidget(self.remember)
        self.share = identify(QCheckBox(), "account.share-responses")
        self.share.setChecked(session.study is not None and session.study.choice is not False)
        self.share_hint = QLabel()
        self.share_hint.setWordWrap(True)
        style_text(self.share_hint, "caption")
        self.share.toggled.connect(self._sync)
        layout.addWidget(self.share)
        layout.addWidget(self.share_hint)

        self.send = identify(QPushButton(), "account.challenge")
        self.wechat = identify(QPushButton(), "account.wechat")
        self.submit = identify(QPushButton(), "account.verify")
        self.retry = QPushButton()
        self.forget = identify(QPushButton(), "account.forget")
        self.cancel = QPushButton()
        for button in (self.submit, self.send, self.wechat, self.retry, self.forget, self.cancel):
            button.setAutoDefault(False)
            layout.addWidget(button)
        self.notice = notice_label(purchase=False)
        layout.addWidget(self.notice)
        style_button(self.send, "primary")
        style_button(self.submit, "primary")
        style_button(self.wechat, "secondary")
        self.wechat.setIcon(wechat_icon())
        self.wechat.setIconSize(QSize(22, 22))
        style_button(self.retry, "primary")
        style_button(self.forget, "secondary")
        style_button(self.cancel, "quiet", compact=True)
        self.cancel.clicked.connect(self._back)
        self.send.clicked.connect(self._create)
        self.resend.clicked.connect(self._create)
        self.wechat.clicked.connect(self._choose_wechat)
        self.submit.clicked.connect(self.verify)
        self.retry.clicked.connect(session.restore)
        self.forget.clicked.connect(lambda: session.clear("signout_offline"))
        self.code.returnPressed.connect(self.submit.click)
        self.password.returnPressed.connect(self.submit.click)
        self.address.returnPressed.connect(self.send.click)
        self.method.currentIndexChanged.connect(self._reset_limit)
        self.address.textEdited.connect(self._address_edited)

    def _choose_wechat(self) -> None:
        self._wechat = True
        self._reset_limit()
        if self.session.active or self.session.credentials is None:
            self._create()

    def _address_edited(self) -> None:
        if self._retry_at or self._error:
            self._reset_limit()

    def _reset_limit(self) -> None:
        self._error = ""
        self._retry_at = 0.0
        self._sync()

    def start(
        self, *, scope: ReauthScope | None = None, identities: list[models.IdentityResponse] | None = None,
        description: Callable[[], str] | None = None,
    ) -> None:
        self.stop()
        self.scope = scope
        self._description = description
        self.identities = identities or []
        self._error = self.session.notice
        self.address.clear()
        self.method.blockSignals(True)
        self.method.clear()
        for identity in self.identities:
            self.method.addItem(identity_icon(identity.kind), identity_label(identity), identity.kind)
        self.method.blockSignals(False)
        self.retranslate_ui()

    def stop(self) -> None:
        self._poll.stop()
        self._countdown.stop()
        self._retry_at = 0.0
        if self._reply:
            self._reply.abort()
            self._reply = None
        self.challenge = None
        self._wechat = False
        self._prompt = ""
        self.password.clear()
        self.code.clear()

    def _back(self) -> None:
        if self.challenge or self._wechat or self._prompt or self._error == "credentials_clear_failed":
            self.stop()
            self._error = ""
            self._sync()
            reveal(self)
            (self.send if self.scope else self.address).setFocus()
        elif self.session.active:
            self.on_done()
        else:
            self.window().close()

    def retranslate_ui(self) -> None:
        for i, identity in enumerate(self.identities):
            self.method.setItemText(i, identity_label(identity))
        self.method.setAccessibleName(self.tr("Verify with"))
        for editor, name in (
            (self.address, self.tr("Phone number or email")),
            (self.code, self.tr("6-digit code")),
            (self.password, self.tr("Old password")),
        ):
            editor.setAccessibleName(name)
            editor.setPlaceholderText(name)
        set_notice(self.notice, purchase=False)
        self.remember.setText(self.tr("Stay signed in"))
        self.share.setText(self.tr("Share questions, answers and interactions"))
        self.share_hint.setText(self.tr("Used for analysis and human review for 30 days. Optional, change anytime in Settings."))
        self.retry.setText(self.tr("Retry saved login"))
        self.forget.setText(self.tr("Remove saved login"))
        self._sync()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def _is_wechat(self) -> bool:
        return self.method.currentData() == "wechat" if self.scope else self._wechat

    def _instructions(self) -> str:
        lines = [self._description()] if self._description else []
        if self._prompt:
            return "\n".join(lines)
        if self._is_wechat():
            if not self.challenge:
                lines.append(self.tr("WeChat authorization will open in your browser."))
        elif self.challenge:
            if self.scope:
                recipient = self.method.currentText()
            else:
                address = self.address.text().strip()
                local, at, domain = address.partition("@")
                recipient = f"{local[:1]}***@{domain}" if at else f"***{address[-4:]}"
            lines.append(self.tr("Code sent to {recipient}").format(recipient=recipient))
        elif self.scope and len(self.identities) == 1:
            lines.append(self.method.currentText())
        return "\n".join(lines)

    def _sync(self) -> None:
        login = self.session.active is None
        waiting = self.challenge is not None
        wechat = self._is_wechat()
        recovering = self._error in {"restore_failed", "credentials_clear_failed"}
        entry = not (self.session.restoring or recovering or waiting or self._prompt or self._wechat)
        self.wechat.setText(self.tr("Sign in with WeChat") if login else self.tr("Link WeChat"))
        if self.session.restoring:
            title = self.tr("Signing in…")
        elif self._prompt == "legacy":
            title = self.tr("Enter your old password")
        elif self.scope:
            title = self.tr("Verify your identity")
        elif wechat:
            title = self.wechat.text()
        elif waiting:
            title = self.tr("Enter verification code")
        elif login:
            title = self.tr("Sign in to Xenix")
        else:
            title = self.tr("Link a sign-in method")
        self.title.setText(title)
        show_mark = self._wechat and not self._prompt
        self.brand.setVisible((login and entry) or show_mark)
        if not self.brand.isHidden():
            mark = self.wechat.icon() if show_mark else self._logo
            self.brand.setPixmap(mark.pixmap(QSize(30, 30), self.devicePixelRatioF()))
        self.info.setText(self._instructions())
        self.info.setVisible(bool(self.info.text()))
        self.method.setVisible(entry and bool(self.scope) and len(self.identities) > 1)
        self.notice.setVisible(login and not recovering and not self.session.restoring)
        self.address.setVisible(entry and not self.scope)
        self.wechat.setVisible(self.session.wechat_login and entry and not self.scope)
        self.password.setVisible(self._prompt == "legacy")
        entering_code = waiting and not wechat and self._prompt != "legacy"
        self.code.setVisible(entering_code)
        self.resend.setVisible(entering_code)
        sharing = login and self.session.study is not None and (entering_code or (wechat and not waiting))
        self.share.setVisible(sharing)
        self.share_hint.setVisible(sharing)
        self.remember.setVisible(login and self.session.credentials is not None and (entering_code or (wechat and not waiting)))
        self.retry.setVisible(self._error == "restore_failed")
        self.forget.setVisible(recovering)
        self.cancel.setVisible(not login or waiting or self._wechat or bool(self._prompt) or self._error == "credentials_clear_failed")
        self.cancel.setText(self.tr("Sign in") if recovering else self.tr("Back"))
        self.submit.setVisible(waiting)
        sharing_login = sharing and self.share.isChecked()
        if wechat:
            self.submit.setText(self.tr("Check authorization"))
        elif sharing_login:
            self.submit.setText(self.tr("Sign in and share"))
        else:
            self.submit.setText(self.tr("Sign in") if login else self.tr("Verify"))
        self.send.setVisible(not (self.session.restoring or recovering or waiting))
        if wechat and sharing_login:
            self.send.setText(self.tr("Authorize WeChat sign-in and share"))
        else:
            self.send.setText(self.tr("Open WeChat authorization") if wechat else self.tr("Send code"))
        self._tick()

    def _tick(self) -> None:
        now = datetime.now(UTC)
        if self.challenge and not self._reply and datetime.fromisoformat(self.challenge.expiresAt) <= now:
            self._failed("challenge_expired")
            return
        busy = self._reply is not None or self.session.restoring
        for control in (self.address, self.code, self.password, self.method, self.remember, self.share,
                        self.wechat, self.retry, self.forget):
            control.setEnabled(not busy)
        limited = max(0, ceil(self._retry_at - monotonic()))
        self.submit.setEnabled(not busy and not limited)
        message = account_error(self._error) if self._error else ""
        if limited:
            message = self.tr("Too many requests. Try again in {n}s.").format(n=limited)
        elif self._retry_at:
            self._retry_at = 0.0
            self._error = message = ""
        elif self._prompt == "legacy" and self._error == "invalid_proof":
            message = self.tr("Code or password is incorrect.")
        elif self.challenge and self._is_wechat() and not self._error:
            message = self.tr("Finish WeChat authorization in your browser.")
        if self._error == "device_conflict":
            message += "\n" + self.tr("Device code: {code}").format(code=self.session.device[:16])
        self.feedback.setText(message)
        self.feedback.setVisible(bool(message))
        remaining = 0
        if self.challenge:
            remaining = max(limited, ceil((datetime.fromisoformat(self.challenge.retryAt) - now).total_seconds()))
            self.resend.setText(self.tr("Resend in {n}s").format(n=remaining) if remaining else self.tr("Resend"))
        elif not limited:
            self._countdown.stop()
        self.send.setEnabled(not busy and not limited)
        self.resend.setEnabled(not busy and not remaining)

    def _create(self) -> None:
        if self._reply or self.session.restoring:
            return
        body: inputs.ChallengeRequest
        if self.scope:
            identity_id = self.identities[self.method.currentIndex()].id
            body = {"purpose": "reauth", "identityId": identity_id, "scope": self.scope}
        else:
            identity: inputs.IdentityEmail | inputs.IdentitySms | inputs.IdentityWechat
            address = self.address.text().strip()
            if self._wechat:
                identity = {"kind": "wechat"}
            elif "@" in address:
                identity = {"kind": "email", "email": address}
            elif address:
                identity = {"kind": "sms", "phone": address}
            else:
                self.address.setFocus()
                self._failed("invalid_request")
                return
            if self.session.active:
                body = {"purpose": "bind", "identity": identity}
            else:
                body = {"purpose": "login", "identity": identity}
        self._request(api.create_challenge(body=body), self._sent)

    def _request[T](self, operation: api.Request[T], apply: Callable[[T], None]) -> None:
        def finished(value: T) -> None:
            self._reply = None
            apply(value)

        self._reply = self.session.send(operation, finished, self._failed)
        self._tick()

    def _sent(self, challenge: models.ChallengeResponse) -> None:
        entering = self.challenge is None
        self.challenge = challenge
        self._error = self._prompt = ""
        self.password.clear()
        self.code.clear()
        self._countdown.start()
        self._sync()
        if entering:
            reveal(self)
        if not self.challenge:
            return
        if self._is_wechat():
            url = QUrl(challenge.authorizationUrl or "")
            origin = QUrl(self.session.api_url)
            local = origin.scheme() == url.scheme() == "http" and origin.authority() == url.authority()
            if not challenge.claimToken or not (local or (url.scheme() == "https" and url.host())):
                self._failed("invalid_response")
                return
            if not QDesktopServices.openUrl(url):
                self.stop()
                self._failed("identity_provider_unavailable")
                return
            self._poll.start(2000)
        else:
            self.code.setFocus()

    def verify(self) -> None:
        if self._reply or not self.challenge or self._retry_at > monotonic():
            return
        self._poll.stop()
        body: inputs.VerifyRequest
        if self.challenge.claimToken:
            body = {"claimToken": self.challenge.claimToken}
        elif self._prompt == "legacy":
            body = {"code": self.code.text(), "legacyPassword": self.password.text()}
        else:
            body = {"code": self.code.text()}
        self._request(api.verify_challenge(id=self.challenge.challengeId, body=body), self._verified)

    def _verified(self, result: models.VerifyResponse | models.PendingResponse) -> None:
        if result.status == "pending":
            self._error = ""
            self._tick()
            if self.challenge:
                self._poll.start(2000)
        elif result.status == "signed_in":
            self.stop()
            if self.session.study is not None:
                save_sharing(self, self.session.study, self.share.isChecked())
            self.session.verify_account(Credential(result.accountId, result.token), remember=self.remember.isChecked())
        elif result.status == "bound":
            self.on_done()
        elif result.status == "verified" and self.scope:
            scope = self.scope
            self.stop()
            if scope["action"] == "unlink_identity":
                request = api.unlink_identity(id=scope["targetId"], x_reauth_proof=result.proof)
            elif scope["action"] == "revoke_session":
                request = api.revoke_session(id=scope["targetId"], x_reauth_proof=result.proof)
            else:
                request = api.revoke_all_sessions(x_reauth_proof=result.proof)
            self._request(request, self._revoked)
        else:
            self._failed(result.status)

    def _revoked(self, _: None) -> None:
        if self.scope and self.scope["action"] == "revoke_all_sessions":
            self.session.clear()
        else:
            self.on_done()

    def _failed(self, code: str) -> None:
        if code == "rate_limited" and self._reply:
            delay = bytes(self._reply.rawHeader("Retry-After").data())
            if delay.isdigit() and len(delay) <= 9:
                self._retry_at = monotonic() + int(delay)
                self._countdown.start()
        self._reply = None
        self._error = code
        if code == "identity_conflict" and not self.session.active and self.challenge and "@" in self.address.text():
            self._prompt = "legacy"
            self._error = ""
        elif code in {"device_conflict", "device_required", "registration_domain", "challenge_expired", "denied", "cancelled", "invalid_response"}:
            self.stop()
        self._sync()
        if self._prompt == "legacy":
            self.password.setFocus()
        elif self.challenge and not self._is_wechat():
            self.code.setFocus()
