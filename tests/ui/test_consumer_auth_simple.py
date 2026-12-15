from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QLineEdit, QPushButton, QWidget

from tests.support.consumer_http import CHALLENGE, VERIFY, loopback, sample
from xenix.consumer import ConsumerSession
from xenix.consumer_credentials import CredentialStore
from xenix.ui.consumer_auth import ConsumerAuth


@pytest.fixture
def login(qtbot):
    owner = QWidget()
    qtbot.addWidget(owner)
    with loopback() as backend:
        store = Mock(spec=CredentialStore)
        session = ConsumerSession(backend.url, store)
        auth = ConsumerAuth(session, lambda: None, owner)
        auth.start()
        owner.show()
        try:
            yield backend, auth, store
        finally:
            auth.stop()
            session.shutdown()


def test_simple_login_starts_with_one_input_and_two_actions(login):
    _, auth, _ = login
    assert [w for w in auth.findChildren(QLineEdit) if w.isVisible()] == [auth.address]
    assert {w for w in auth.findChildren(QPushButton) if w.isVisible()} == {auth.send, auth.wechat}
    assert not any(w.isVisible() for w in (auth.method, auth.remember, auth.info, auth.feedback))


@pytest.mark.parametrize("kind", ["email", "wechat"])
def test_invite_is_only_requested_when_required_and_retries_the_same_channel(login, qtbot, monkeypatch, kind):
    backend, auth, store = login
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    now = datetime.now(UTC)
    challenge = sample("POST " + CHALLENGE, kind) | {
        "expiresAt": (now + timedelta(minutes=5)).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "retryAt": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if kind == "wechat":
        challenge["authorizationUrl"] = backend.url + "/authorize"
        auth.wechat.click()
        assert auth.remember.isVisible() and not auth.address.isVisible() and not opened
        auth.remember.setChecked(False)
    else:
        auth.address.setText(" 123@example.com ")
    path = CHALLENGE + "/" + challenge["challengeId"] + "/verify"
    for attempt in range(2):
        backend.respond("POST", CHALLENGE, challenge, status=201)
        auth.send.click()
        qtbot.waitUntil(auth.submit.isVisible)
        assert not auth.invite.isVisible() and not auth.address.isVisible()
        data = backend.calls[-1].data
        assert data["identity"]["kind"] == kind
        if kind == "email":
            assert data["identity"]["email"] == "123@example.com"
            assert "1***@example.com" in auth.info.text() and "123@example.com" not in auth.info.text()
            assert auth.remember.isVisible()
            auth.remember.setChecked(False)
            auth.code.setText("123456")
        if attempt == 0:
            assert "inviteCode" not in data
            backend.respond("POST", path, sample("POST " + VERIFY, "signup_restricted"), status=403)
            auth.submit.click()
            qtbot.waitUntil(auth.invite.isVisible)
            assert not any(w.isVisible() for w in (auth.wechat, auth.code, auth.password, auth.address))
            auth.invite.setText("synthetic-invitation")
        else:
            assert data["inviteCode"] == "synthetic-invitation"
            backend.respond("POST", path, sample("POST " + VERIFY, "signed_in"))
            backend.get("/v1/me")
            auth.submit.click()
            qtbot.waitUntil(lambda: auth.session.active is not None)
    assert len(opened) == (2 if kind == "wechat" else 0)
    assert not auth.invite.text()
    store.write.assert_not_called()
    store.clear.assert_called_once()
