"""Present account security, sign-in methods, and device sessions."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QCoreApplication, QSize, Qt
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QVBoxLayout,
)

from ..consumer_api import models
from .consumer_auth import ReauthScope, account_error, identity_icon, identity_label
from .semantic_identity import identify

from .design import separator
from .consumer_account_widgets import (
    DEVICES, METHODS, _button, _details, _label, _row, _time,
)


def render_security(
    layout: QVBoxLayout, open_page: Callable[[int], None], sign_out: Callable[[], None],
) -> None:
    methods = _row(QCoreApplication.translate("ConsumerAccountDialog", "Sign-in methods"), "", partial(open_page, METHODS))
    devices = _row(QCoreApplication.translate("ConsumerAccountDialog", "Signed-in sessions"), "", partial(open_page, DEVICES))
    layout.addWidget(identify(methods, "account.methods"))
    layout.addWidget(identify(devices, "account.devices"))
    layout.addStretch(2)
    layout.addWidget(separator())
    signout = _button(QCoreApplication.translate("ConsumerAccountDialog", "Sign out"), sign_out, "destructive")
    layout.addWidget(identify(signout, "account.sign-out"))


def render_methods(
    layout: QVBoxLayout, identities: list[models.IdentityResponse], account_id: str, density: float,
    verify: Callable[[ReauthScope, Callable[[], str]], None], bind: Callable[[], None],
) -> None:
    methods = QGridLayout()
    methods.setColumnStretch(2, 1)
    for row, identity in enumerate(identities):
        mark = QLabel()
        mark.setPixmap(identity_icon(identity.kind).pixmap(QSize(21, 21), density))
        methods.addWidget(mark, row, 0)
        if identity.kind == "wechat":
            methods.addWidget(_label(identity_label(identity)), row, 1, 1, 2)
        else:
            kind = QCoreApplication.translate("ConsumerAccountDialog", "Email") if identity.kind == "email" else QCoreApplication.translate("ConsumerAccountDialog", "Phone")
            methods.addWidget(_label(kind), row, 1)
            methods.addWidget(_label(identity.label), row, 2)

        def describe_unlink(target: models.IdentityResponse = identity) -> str:
            return QCoreApplication.translate("ConsumerAccountDialog", "Verify to unlink {identity}.").format(identity=identity_label(target))

        unlink = _button(QCoreApplication.translate("ConsumerAccountDialog", "Unlink"), partial(verify,
            {"action": "unlink_identity", "targetId": identity.id}, describe_unlink,
        ), "destructive")
        unlink.setEnabled(len(identities) > 1)
        if not unlink.isEnabled():
            unlink.setToolTip(account_error("last_identity"))
        methods.addWidget(identify(unlink, "account.unlink"), row, 3)
    layout.addLayout(methods)
    layout.addWidget(identify(_button(QCoreApplication.translate("ConsumerAccountDialog", "Link method"), bind), "account.bind"))
    reference = _button(QCoreApplication.translate("ConsumerAccountDialog", "Account ID"), None, "quiet")
    _details(layout, reference, account_id)

def render_devices(
    layout: QVBoxLayout, sessions: list[models.Session], verify: Callable[[ReauthScope, Callable[[], str]], None],
) -> None:
    for session in sessions:
        row = QHBoxLayout()
        if session.current:
            row.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "This computer")), 1)
            expiry = _label(QCoreApplication.translate("ConsumerAccountDialog", "Expires {time}").format(time=_time(session.expiresAt)), "caption")
            expiry.setWordWrap(False)
            row.addWidget(expiry)
        else:
            row.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "Signed in {time}").format(time=_time(session.createdAt))), 1)

            def describe_revoke(at: str = session.createdAt) -> str:
                return QCoreApplication.translate("ConsumerAccountDialog", "Verify to revoke the session started {time}.").format(time=_time(at))

            revoke = _button(QCoreApplication.translate("ConsumerAccountDialog", "Revoke"), partial(verify,
                {"action": "revoke_session", "targetId": session.id}, describe_revoke,
            ), "destructive")
            row.addWidget(identify(revoke, "account.revoke"))
        layout.addLayout(row)
    if not any(not device.current for device in sessions):
        return
    all_sessions = _button(QCoreApplication.translate("ConsumerAccountDialog", "Sign out everywhere"), lambda: verify(
        {"action": "revoke_all_sessions"}, lambda: QCoreApplication.translate("ConsumerAccountDialog", "Verify to end all sessions, including this one."),
    ), "destructive")
    layout.addWidget(identify(all_sessions, "account.revoke-all"), 0, Qt.AlignmentFlag.AlignRight)
