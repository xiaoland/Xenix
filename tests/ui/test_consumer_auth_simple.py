from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QLineEdit, QPushButton, QWidget

from tests.support.consumer_http import CHALLENGE, VERIFY, loopback, sample
from xenix.consumer import ConsumerSession
from xenix.consumer_study import ResponseStudy
from xenix.consumer_credentials import CredentialStore
from xenix.ui.consumer_auth import ConsumerAuth


@pytest.fixture
def login(qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    with loopback() as backend:
        store = Mock(spec=CredentialStore)
        session = ConsumerSession(backend.url, store)
        session.study = ResponseStudy(session, tmp_path)
        auth = ConsumerAuth(session, lambda: None, owner)
        auth.start()
        owner.show()
        try:
            yield backend, auth, store
        finally:
            auth.stop()
            session.shutdown()


def test_delivery_failure_matches_desktop_request_to_service_log(login, qtbot, caplog):
    backend, auth, _ = login
    backend.respond("POST", CHALLENGE, sample("POST /v1/auth/challenges", "delivery_unavailable"), status=503)
    auth.address.setText("alice@example.net")
    auth.send.click()
    qtbot.waitUntil(lambda: "delivery_unavailable" in caplog.text)
    request_id = backend.calls[-1].headers["x-request-id"]
    assert request_id in caplog.text
    [failure] = [r for r in caplog.records if r.getMessage() == "desktop.http.failed"]
    assert vars(failure)["xenix.request"] == sha256(request_id.encode()).hexdigest()[:32]
    assert "status=503" in caplog.text


def test_simple_login_starts_with_one_input_and_two_actions(login):
    _, auth, _ = login
    assert auth.notice.isVisible() and auth.notice.openExternalLinks()
    assert "/legal/terms/" in auth.notice.text() and "/legal/privacy/" in auth.notice.text()
    assert [w for w in auth.findChildren(QLineEdit) if w.isVisible()] == [auth.address]
    assert {w for w in auth.findChildren(QPushButton) if w.isVisible()} == {auth.send, auth.wechat}
    assert not any(w.isVisible() for w in (auth.method, auth.remember, auth.info, auth.feedback))


@pytest.mark.parametrize("kind", ["email", "wechat"])
def test_login_completes_after_one_challenge(login, qtbot, monkeypatch, kind):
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
    backend.respond("POST", CHALLENGE, challenge, status=201)
    auth.send.click()
    qtbot.waitUntil(auth.submit.isVisible)
    assert not auth.address.isVisible()
    data = backend.calls[-1].data
    assert data["identity"]["kind"] == kind
    if kind == "email":
        assert data["identity"]["email"] == "123@example.com"
        assert "1***@example.com" in auth.info.text() and "123@example.com" not in auth.info.text()
        assert auth.remember.isVisible()
        auth.remember.setChecked(False)
        assert auth.share.isVisible() and auth.share.isChecked()
        auth.share.click()
        auth.code.setText("123456")
    assert set(data) == {"purpose", "identity"}
    backend.respond("POST", path, sample("POST " + VERIFY, "signed_in"))
    backend.get("/v1/me")
    auth.submit.click()
    qtbot.waitUntil(lambda: auth.session.active is not None)
    assert auth.session.study.choice == (kind == "wechat")
    assert len(opened) == (1 if kind == "wechat" else 0)
    store.write.assert_not_called()
    store.clear.assert_called_once()
