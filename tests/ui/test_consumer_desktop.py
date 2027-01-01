from __future__ import annotations

from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QKeySequenceEdit, QLabel, QPushButton, QTabWidget, QWidget

from tests.support.consumer_http import CHALLENGE, CHAT, VERIFY, loopback, sample
from tests.support.readability import assert_readable_name
from tests.support.ui_queries import find_control, find_controls
from tests.ui.scenario_adapter import capture
from xenix.consumer import AccountSession, ConsumerSession
from xenix.consumer_study import ResponseStudy
from xenix.consumer_api import models
from xenix.consumer_credentials import Credential
from xenix.consumer_gateway import ConsumerLLMService, LocalWorkers
from xenix.edition import AUTOMATIC_TITLES_OFF_FILE
from xenix.i18n import TranslationManager
from xenix.services.ai_settings import AISettingsService
from xenix.services.llm import ProviderMessage
from xenix.services.transcription import VOCABULARY_FILE, VoiceVocabulary
from xenix.ui.consumer_account import DEVICES, ENTRIES, METHODS, ORDERS, SECURITY, STORE, USAGE, VALIDITY, WALLET, ConsumerAccountButton, ConsumerAccountDialog
from xenix.ui.consumer_account_widgets import _credits
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.conversation.model_menu import ModelCatalog, PRICE
from xenix.ui.conversation_model_selection import ConversationModelSelection
from xenix.ui.conversation.shortcuts import SHORTCUT_SETTINGS_FILE, ConversationShortcuts
from xenix.ui.settings import SettingsCapabilities, SettingsDialog, SettingsEnvironment, SettingsTab


class MemoryCredentials:
    current = None

    def read(self):
        return self.current

    def write(self, credential):
        self.current = credential

    def clear(self):
        self.current = None


@pytest.fixture
def chinese_ui(qapp, app_paths):
    translation = TranslationManager(qapp, app_paths)
    previous = translation.current_locale()
    translation.set_locale("zh_CN", persist=False)
    try:
        yield translation
    finally:
        translation.set_locale(previous, persist=False)


@pytest.fixture
def desktop(qtbot, chinese_ui):
    owner = QWidget()
    qtbot.addWidget(owner)
    with loopback() as backend:
        store = MemoryCredentials()
        session = ConsumerSession(backend.url, store)
        dialog = ConsumerAccountDialog(session, owner)
        dialog.show()
        try:
            yield backend, session, dialog, store
        finally:
            dialog.close()
            session.shutdown()


def instant(seconds):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def challenge(backend, kind="email"):
    data = sample("POST " + CHALLENGE, kind) | {"expiresAt": instant(240), "retryAt": instant(30)}
    if kind == "wechat":
        data["authorizationUrl"] = backend.url + "/authorize"
    backend.respond("POST", CHALLENGE, data, status=201)
    return CHALLENGE + "/" + data["challengeId"] + "/verify"


def sign_in(qtbot, backend, dialog, *, capture_code=False):
    auth = dialog.auth
    auth.address.setText("alice@example.com")
    path = challenge(backend)
    auth.send.click()
    qtbot.waitUntil(auth.code.isVisible)
    if capture_code:
        capture(dialog, "sign-in-code")
    assert backend.calls[0].data == {"purpose": "login", "identity": {"kind": "email", "email": "alice@example.com"}}
    assert "authorization" not in backend.calls[0].headers
    backend.respond("POST", path, sample("POST " + VERIFY, "signed_in"))
    backend.get("/v1/me")
    backend.balance()
    auth.code.setText("123456")
    auth.submit.click()
    qtbot.waitUntil(lambda: dialog.loaded == WALLET)
    assert backend.calls[1].data == {"code": "123456"}
    assert dialog.wallet.available == sample("GET /v1/wallet")["available"]


def test_hosted_sign_in_does_not_offer_the_local_wechat_double(qtbot, qapp, app_paths):
    owner = QWidget()
    qtbot.addWidget(owner)
    session = ConsumerSession("https://account.example.invalid")
    dialog = ConsumerAccountDialog(session, owner)
    try:
        dialog.show()
        assert dialog.auth.wechat.isHidden()
        assert dialog.auth.send.isVisible()
    finally:
        dialog.close()
        session.shutdown()


@pytest.mark.parametrize(("value", "short", "full"), [
    (0, "0", "0"),
    (12000, "12,000", "12,000"),
    (1.005, "1.01", "1.005"),
    (-2.675, "-2.68", "-2.675"),
    (0.000001, "≈0", "0.000001"),
    (-0.002003, "≈0", "-0.002003"),
    (99.999999, "100", "99.999999"),
])
def test_credit_precision(value, short, full):
    assert _credits(value) == short
    assert _credits(value, full=True) == full


def test_wallet_precision_switch_uses_the_same_balance_without_refetching(qtbot, desktop):
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    backend.get("/v1/me")
    backend.get("/v1/wallet", available=98.765432)
    dialog.refresh.click()
    qtbot.waitUntil(lambda: dialog.wallet.available == 98.765432)
    toggle = find_control(dialog, "account.credit-precision", QPushButton)
    count = len(backend.calls)
    assert find_control(dialog, "account.balance", QLabel).text() == "98.77"
    capture(dialog, "credits-rounded")
    toggle.click()
    assert find_control(dialog, "account.balance", QLabel).text() == "98.765432"
    capture(dialog, "credits-expanded")
    toggle.click()
    assert find_control(dialog, "account.balance", QLabel).text() == "98.77"
    assert dialog.wallet.available == 98.765432 and len(backend.calls) == count


def test_usage_hover_reads_the_same_unrounded_conversation_total(qtbot, desktop, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QToolTip

    from xenix.services.agent.chatbot_events import ChatbotEvent, ChatbotEventAuthor, ChatbotEventKind
    from xenix.ui.conversation.widgets import UsageOverviewItem

    backend, session, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    backend.get("/v1/wallet")
    button = ConsumerAccountButton(session, lambda _: None)
    qtbot.addWidget(button)
    key = str(uuid4())
    path = f"/v1/usage/conversations/{key}"
    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda _pos, text, _label: shown.append(text))
    for index in (1, 2):
        event = ChatbotEvent(
            id=f"usage-{index}", kind=ChatbotEventKind.USAGE, author=ChatbotEventAuthor.ASSISTANT,
            usage_payload={"input_tokens": index * 1000, "output_tokens": 20, "conversation_id": key},
        )
        item = UsageOverviewItem(event, tooltip=button.show_conversation_usage)
        qtbot.addWidget(item)
        label = item.findChild(QLabel, "chatUsageOverviewLabel")
        monkeypatch.setattr(QApplication, "widgetAt", lambda _point, target=label: target)
        backend.respond("GET", path, {"charged": 0.002003, "pending": False, "since": "2026-12-21T01:02:03.000Z"})
        center = label.rect().center()
        QApplication.sendEvent(label, QHelpEvent(QEvent.Type.ToolTip, center, label.mapToGlobal(center)))
        qtbot.waitUntil(lambda n=index: len(shown) == n)
        assert shown[-1].splitlines()[0] == "整个会话累计消耗 0.002003 积分"
    assert shown[0] == shown[1]
    assert [call.path for call in backend.calls].count(path) == 2


def test_validity_lists_remaining_amounts_and_sources(qtbot, desktop):
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    validity = find_control(dialog, "account.validity", QPushButton)
    assert "60" in validity.text() and "2026" in validity.text()
    free = sample("GET /v1/wallet")["validity"][0]
    parts = [
        free | {"available": 0.012345, "buckets": free["buckets"] | {"free": 0.012345}},
        {"expiresAt": None, "available": 300, "buckets": free["buckets"] | {"free": 0, "purchase": 300}},
    ]
    backend.get("/v1/me")
    backend.get("/v1/wallet", available=300.012345, validity=parts)
    validity.click()
    qtbot.waitUntil(lambda: dialog.loaded == VALIDITY)
    assert [label.text() for label in find_controls(dialog, "account.validity-amount", QLabel)] == [
        "0.01 积分", "300 积分",
    ]
    find_control(dialog, "account.credit-precision", QPushButton).click()
    assert [label.text() for label in find_controls(dialog, "account.validity-amount", QLabel)] == [
        "0.012345 积分", "300 积分",
    ]
    assert [label.text() for label in find_controls(dialog, "account.validity-source", QLabel)] == [
        "赠送 0.012345", "购买 300",
    ]
    assert any(label.text() == "长期有效" for label in dialog.view.widget().findChildren(QLabel))
    backend.get("/v1/me")
    backend.get("/v1/wallet", available=300, validity=parts[1:], nextExpiryAt=None)
    dialog.back.click()
    qtbot.waitUntil(lambda: dialog.loaded == WALLET)
    assert "长期有效" in find_control(dialog, "account.validity", QPushButton).text()


def test_cashier_creates_only_the_selected_channel_after_confirmation(qtbot, desktop, monkeypatch):
    monkeypatch.setattr("xenix.ui.consumer_account_shop.ENVIRONMENT_PURCHASES", True)
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    quote = sample("GET /v1/catalog", "available")["items"][0] | {"channels": ["jinshuju", "mbd"]}
    backend.respond("GET", "/v1/catalog", {"items": [quote]})
    find_control(dialog, "account.store", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    find_control(dialog, "account.buy", QPushButton).click()
    assert find_control(dialog, "account.payment-method", QPushButton, reference="jinshuju").isChecked()
    find_control(dialog, "account.payment-method", QPushButton, reference="mbd").click()
    assert find_control(dialog, "account.payment-method", QPushButton, reference="mbd").isChecked()
    assert not any(call.path == "/v1/orders" for call in backend.calls)
    order = sample("POST /v1/orders", "pending")
    url = "https://mbd.pub/o/bread/demo%3D?out_order_id=" + order["id"].replace("-", "")
    backend.respond("POST", "/v1/orders", order | {
        "quote": quote | {"channels": ["mbd"]}, "payment": {"type": "qr", "codeUrl": url},
        "createdAt": instant(-10), "expiresAt": instant(600),
    })
    labels = [label.text() for label in dialog.findChildren(QLabel) if label.isVisible()]
    assert any("/legal/credits/" in text and "/legal/refund/" in text for text in labels)
    notice = QApplication.translate(
        "Account", "Real payment. Credits stay here and do not transfer automatically to your public account.",
    )
    assert notice in labels, labels
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None)
    assert backend.calls[-1].data == {"quoteId": quote["quoteId"], "channel": "mbd"}
    assert dialog.order.quote.channels == ["mbd"]


def test_wallet_distinguishes_temporary_holds_from_charges_and_links_the_order(qtbot, desktop):
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    assert not dialog.findChildren(QTabWidget) and not dialog.entries
    assert not any(call.path == "/v1/wallet/entries" for call in backend.calls)
    assert not find_controls(dialog, "account.sign-out", QWidget) and not dialog.refresh.isVisible()
    backend.get("/v1/usage", "page")
    find_control(dialog, "account.usage", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == USAGE)
    backend.get("/v1/wallet/entries", "page")
    find_control(dialog, "account.history", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == ENTRIES)
    entry = dialog.entries[0]
    order_id = str(uuid4())
    source = entry.source.model_copy(update={"type": "order", "reference": order_id})
    dialog.entries = [
        entry.model_copy(update={"action": "release", "amount": 116}),
        entry.model_copy(update={"action": "settle", "amount": -6}),
        entry.model_copy(update={"action": "reserve", "amount": -122}),
        entry.model_copy(update={"action": "grant", "amount": 12000, "requestId": None, "source": source}),
    ]
    dialog._render()
    rows = find_controls(dialog, "account.entry", QPushButton)
    assert [row.accessibleName().split(QCoreApplication.translate("ConsumerAccountDialog", ", "))[-1] for row in rows] == ["-6", "+12,000"]
    labels = dialog.view.findChildren(QLabel)
    assert all(not label.isVisible() for label in labels if order_id in label.text() or entry.requestId in label.text())
    holds = find_control(dialog, "account.holds", QPushButton)
    holds.click()
    assert any(label.isVisible() and "116" in label.text() and "122" in label.text() for label in labels)
    holds.click()
    rows[0].click()
    rows[1].click()
    assert any(label.isVisible() and entry.requestId in label.text() for label in labels)
    assert any(label.isVisible() and order_id in label.text() for label in labels)


def test_catalog_labels_fit_after_app_style_is_applied(qtbot, desktop):
    from xenix.ui.design import _application_style_sheet

    backend, _, dialog, _ = desktop
    dialog.setStyleSheet(_application_style_sheet())
    sign_in(qtbot, backend, dialog)
    pack = sample("GET /v1/catalog", "available")["items"][0]
    quotes = [
        pack | {"quoteId": str(uuid4()), "channels": ["jinshuju"], "credits": quantity, "amount": price, "validDays": days}
        for quantity, price, days in [(100, 1000, 365), (300, 2899, 90), (500, 4688, None)]
    ]
    backend.respond("GET", "/v1/catalog", {"items": quotes})
    find_control(dialog, "account.store", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    rows = find_controls(dialog, "account.buy", QPushButton)
    assert len(rows) == 3
    assert [r.text() for r in rows] == ["购买"] * 3
    for row in rows:
        assert row.isVisible()
        for label in row.parentWidget().findChildren(QLabel):
            assert "有效" not in label.text()
            if label.text():
                assert label.height() >= label.minimumSizeHint().height()
                assert label.height() >= label.heightForWidth(label.width())


@pytest.mark.parametrize(("channel", "prefix"), [
    ("mbd", "https://mbd.pub/o/bread/demo%3D?out_order_id="),
    ("jinshuju", "https://jinshuju.net/f/QaPack?x_field_1="),
])
@pytest.mark.parametrize("fault", ["", "wrong-order", "wrong-host", "extra-query"])
def test_storefront_only_opens_the_matching_order(qtbot, desktop, monkeypatch, channel, prefix, fault):
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    quote = sample("GET /v1/catalog", "available")["items"][0] | {"channels": [channel]}
    backend.respond("GET", "/v1/catalog", {"items": [quote]})
    find_control(dialog, "account.store", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    order = sample("POST /v1/orders", "pending") | {"quote": quote, "expiresAt": instant(600)}
    ref = uuid4().hex if fault == "wrong-order" else order["id"].replace("-", "")
    url = prefix + ref
    if fault == "wrong-host":
        url = url.replace("/f/", ".invalid/f/").replace("/o/", ".invalid/o/")
    if fault == "extra-query":
        url += "&next=unknown"
    order["payment"] = {"type": "qr", "codeUrl": url}
    backend.respond("POST", "/v1/orders", order)
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: opened.append(u.toString()))
    find_controls(dialog, "account.buy", QPushButton)[0].click()
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None)
    assert backend.calls[-1].data == {"quoteId": quote["quoteId"], "channel": channel}
    assert not dialog.payment_mark.isVisible()
    assert not opened
    if not fault:
        if channel == "jinshuju":
            assert dialog.heading.text() == dialog.tr("Checkout")
            warning = dialog.tr("Scan in WeChat by {time}. Credits are added automatically.")
            assert any(label.text().endswith(warning.split("{time}")[-1]) for label in dialog.findChildren(QLabel))
        find_control(dialog, "account.open-checkout", QPushButton).click()
        assert opened == [url]
    else:
        assert not find_controls(dialog, "account.open-checkout", QPushButton)
        assert not find_controls(dialog, "account.payment-qr", QLabel)


def test_account_checkout_recovery_wallet_usage_and_offline_logout(qtbot, desktop, monkeypatch):
    backend, session, dialog, credentials = desktop
    capture(dialog, "login")
    sign_in(qtbot, backend, dialog, capture_code=True)
    assert credentials.read().account_id == session.active.account.id
    assert "authorization" in backend.calls[-1].headers
    capture(dialog, "wallet")
    catalog = sample("GET /v1/catalog", "available")
    quote = catalog["items"][0]
    order = sample("POST /v1/orders", "pending") | {
        "createdAt": instant(-10), "expiresAt": instant(600), "extension": "future-field",
    }
    backend.respond("GET", "/v1/catalog", catalog)
    find_control(dialog, "account.store", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    capture(dialog, "store")
    backend.respond("POST", "/v1/orders", {}, status=503)
    find_controls(dialog, "account.buy", QPushButton)[0].click()
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(dialog.refresh.isEnabled)
    first_key = backend.calls[-1].headers["idempotency-key"]
    assert UUID(first_key).version == 4
    backend.respond("POST", "/v1/orders", order)
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None)
    assert backend.calls[-1].headers["idempotency-key"] == first_key
    assert backend.calls[-1].data == {"quoteId": quote["quoteId"], "channel": "wechat"}
    assert dialog.payment_mark.isVisible() and not dialog.payment_mark.pixmap().isNull()
    assert find_control(dialog, "account.payment-qr", QLabel).pixmap().width() > 100
    capture(dialog, "payment")
    backend.respond("GET", "/v1/orders", {"items": [order], "nextCursor": None})
    find_control(dialog, "account.orders", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == ORDERS)
    capture(dialog, "orders")
    fulfilled = order | {"status": "fulfilled", "payment": None}
    backend.respond("GET", "/v1/orders/" + order["id"], fulfilled)
    backend.get("/v1/me")
    purchased = dialog.wallet.available + quote["credits"]
    backend.get("/v1/wallet", available=purchased)
    find_control(dialog, "account.view-order", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.wallet is not None and dialog.wallet.available == purchased)
    assert dialog.order.status == "fulfilled" and not dialog.payment_mark.isVisible()
    assert not find_controls(dialog, "account.payment-qr", QWidget)
    capture(dialog, "fulfilled")
    backend.respond("GET", "/v1/orders", {"items": [fulfilled], "nextCursor": None})
    backend.get("/v1/me")
    backend.get("/v1/wallet", available=purchased)
    dialog.back.click()
    qtbot.waitUntil(lambda: dialog.loaded == ORDERS)
    dialog.back.click()
    qtbot.waitUntil(lambda: dialog.loaded == WALLET)
    usage = sample("GET /v1/usage", "page")
    released = usage["items"][0]
    charge = released | {
        "requestId": str(uuid4()), "state": "settled", "outcome": "completed",
        "charged": 6, "inputTokens": 6, "outputTokens": 0,
    }
    backend.get("/v1/usage", "page", items=[released, charge])
    find_control(dialog, "account.usage", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == USAGE)
    assert find_control(dialog, "account.usage-group", QPushButton).accessibleName().endswith("−6")
    assert not any(released["requestId"] in label.text() for label in dialog.view.findChildren(QLabel))
    capture(dialog, "usage")
    cursor = dialog.next_cursor
    second = charge | {"requestId": str(uuid4()), "billingBasis": "precharge", "outcome": "deadline",
                       "inputTokens": None, "outputTokens": None}
    backend.respond("GET", "/v1/usage?cursor=" + cursor, {"items": [second], "nextCursor": None})
    find_control(dialog, "account.more", QPushButton).click()
    qtbot.waitUntil(lambda: len(dialog.usage) == 3)
    group = find_control(dialog, "account.usage-group", QPushButton)
    assert "−12" in group.accessibleName()
    group.click()
    assert any(label.isVisible() and second["requestId"] in label.text() for label in dialog.view.findChildren(QLabel))
    retained = QCoreApplication.translate("ConsumerAccountDialog", "No final usage received. Precharge retained.")
    assert any(retained in label.text() for label in dialog.view.findChildren(QLabel))
    backend.get("/v1/me")
    backend.get("/v1/wallet", available=purchased)
    dialog.back.click()
    qtbot.waitUntil(lambda: dialog.loaded == WALLET)
    dialog.profile.click()
    monkeypatch.setattr("xenix.ui.consumer_account.confirm_action", lambda *args, **kwargs: True)
    backend.respond("DELETE", "/v1/auth/session", {}, status=503)
    find_control(dialog, "account.sign-out", QPushButton).click()
    assert credentials.read() is None and session.active is None and dialog.wallet is None and not dialog.orders
    qtbot.waitUntil(lambda: session.notice == "signout_offline")
    assert dialog.auth.isVisible() and dialog.auth.feedback.text()
    assert all(call.path.startswith("/v1/") for call in backend.calls)


def test_wechat_unlink_keeps_its_target_and_verification_method_across_languages(desktop, qtbot, qapp, app_paths):
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    find_control(dialog, "account.security", QPushButton).click()
    email = sample("GET /v1/me/identities")["identities"][0]
    wechat = email | {"id": str(uuid4()), "kind": "wechat", "label": "微信"}
    backend.get("/v1/me/identities", identities=[email, wechat])
    find_control(dialog, "account.methods", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == METHODS)
    assert [w.text() for w in dialog.view.widget().findChildren(QLabel) if "微信" in w.text()] == ["微信"]
    find_controls(dialog, "account.unlink", QPushButton)[1].click()
    auth = dialog.auth
    auth.method.setCurrentIndex(1)
    TranslationManager(qapp, app_paths).set_locale("ja_JP", persist=False)
    qtbot.waitUntil(lambda: auth.method.currentText() == "WeChat")
    assert auth.method.currentData() == "wechat" and not auth.method.itemIcon(1).isNull()
    assert "WeChat" in auth.info.text() and "微信" not in auth.info.text()
    auth.method.setCurrentIndex(0)
    challenge(backend, "reauth")
    auth.send.click()
    qtbot.waitUntil(auth.code.isVisible)
    assert backend.calls[-1].data["scope"]["targetId"] == wechat["id"]
    assert backend.calls[-1].data["identityId"] == email["id"]
    assert email["label"] in auth.info.text()


def test_link_sms_verify_revoke_and_sign_out_everywhere(qtbot, desktop):
    backend, session, dialog, store = desktop
    sign_in(qtbot, backend, dialog)

    find_control(dialog, "account.security", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == SECURITY)
    capture(dialog, "security")
    backend.get("/v1/me/identities")
    find_control(dialog, "account.methods", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == METHODS)
    assert not find_control(dialog, "account.unlink", QPushButton).isEnabled()
    find_control(dialog, "account.bind", QPushButton).click()
    auth = dialog.auth
    auth.address.setText("13800000000")
    path = challenge(backend, "sms")
    auth.send.click()
    qtbot.waitUntil(auth.code.isVisible)
    assert "0000" in auth.info.text() and "13800000000" not in auth.info.text()
    assert backend.calls[-1].data == {"purpose": "bind", "identity": {"kind": "sms", "phone": "13800000000"}}
    backend.respond("POST", path, sample("POST " + VERIFY, "wrong_code"), status=401)
    auth.code.setText("000000")
    auth.submit.click()
    qtbot.waitUntil(auth.submit.isEnabled)
    assert session.active is not None and auth.code.isVisible()
    backend.respond("POST", path, sample("POST " + VERIFY, "bound"))
    backend.get("/v1/me/identities")
    auth.code.setText("123456")
    auth.submit.click()
    qtbot.waitUntil(lambda: dialog.account.isVisible() and dialog.refresh.isEnabled())
    dialog.back.click()
    backend.get("/v1/me/identities")
    backend.get("/v1/auth/sessions")
    find_control(dialog, "account.devices", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == DEVICES)
    proof = sample("POST " + VERIFY, "proof")
    for action in ("revoke_session", "revoke_all_sessions"):
        target = "/v1/auth/sessions"
        scope = {"action": action}
        if action == "revoke_session":
            device = next(s for s in dialog.sessions if not s.current)
            scope["targetId"] = device.id
            target += "/" + device.id
            backend.get("/v1/me/identities")
            backend.get("/v1/auth/sessions")
            button = "account.revoke"
        else:
            button = "account.revoke-all"
        find_control(dialog, button, QPushButton).click()
        path = challenge(backend, "reauth")
        auth.send.click()
        qtbot.waitUntil(auth.code.isVisible)
        assert backend.calls[-1].data == {"purpose": "reauth", "identityId": dialog.identities[0].id, "scope": scope}
        backend.respond("POST", path, proof)
        backend.respond("DELETE", target, status=204)
        auth.code.setText("123456")
        auth.submit.click()
        qtbot.waitUntil(lambda: session.active is None or (dialog.account.isVisible() and dialog.refresh.isEnabled()))
        deletion = next(call for call in backend.calls if call.path == target and call.method == "DELETE")
        assert deletion.headers["x-reauth-proof"] == proof["proof"]
    assert session.active is None and store.current is None


def test_wechat_wait_and_denial_do_not_sign_in_or_send_a_control_request(desktop, qtbot, monkeypatch):
    backend, session, dialog, _ = desktop
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    path = challenge(backend, "wechat")
    auth = dialog.auth
    assert not auth.wechat.icon().isNull()
    auth.wechat.click()
    assert auth.brand.isVisible() and "浏览器" in auth.info.text()
    auth.send.click()
    qtbot.waitUntil(lambda: bool(opened))
    assert opened == [backend.url + "/authorize"]
    backend.respond("POST", path, {"status": "pending"}, status=202)
    auth.submit.click()
    qtbot.waitUntil(auth.submit.isEnabled)
    assert set(backend.calls[-1].data) == {"claimToken"}
    backend.respond("POST", path, {"status": "denied"})
    auth.submit.click()
    qtbot.waitUntil(lambda: auth.challenge is None)
    assert len(backend.calls) == 3
    assert session.active is None and auth.feedback.text()
    assert auth.address.isVisible() and not auth.info.isVisible()


def test_recovery_verifies_owner_and_discards_late_responses(qtbot):
    with loopback() as backend:
        saved = MemoryCredentials()
        me = sample("GET /v1/me")
        saved.current = Credential(me["id"], "z" * 43)
        session = ConsumerSession(backend.url, saved)
        pending = Event()
        backend.respond("GET", "/v1/me", me, wait=pending)
        session.restore()
        qtbot.waitUntil(lambda: len(backend.calls) == 1)
        assert session.restoring and session.active is None
        session.clear()
        pending.set()
        qtbot.waitUntil(lambda: not session._pending)
        assert session.active is None and saved.current is None
        saved.current = Credential(str(uuid4()), "x" * 43)
        backend.get("/v1/me")
        session.restore()
        qtbot.waitUntil(lambda: not session.restoring)
        assert session.active is None and saved.current is None
        saved.current = Credential(me["id"], "y" * 43)
        backend.get("/v1/me")
        session.restore()
        qtbot.waitUntil(lambda: not session.restoring)
        assert session.active == AccountSession(models.MeResponse.model_validate(me), "y" * 43)
        session.invalidate("x" * 43)
        assert session.active is not None
        backend.respond("GET", "/v1/wallet", sample("GET /v1/wallet", "unauthorized"), status=401)
        from xenix.consumer_api import operations as api

        session.send(api.get_wallet(), lambda _: pytest.fail(), lambda _: None)
        qtbot.waitUntil(lambda: session.active is None)
        assert saved.current is None


def test_consumer_preferences_ignore_self_hosted_files_and_do_not_create_editors(chinese_ui, qtbot, app_paths):
    ai = AISettingsService(app_paths)
    workers = LocalWorkers(app_paths)
    for path in (ai.settings_path, workers.settings_path):
        path.write_text("invalid settings")
    assert [worker.id for worker in workers.load().workers] == ["local"]
    study = ResponseStudy(ConsumerSession("http://127.0.0.1:8788", None), app_paths.config)
    dialog = SettingsDialog(
        SettingsEnvironment(
            app_paths,
            app_paths.logs / "xenix.log",
            app_paths.state / "xenix.db",
            chinese_ui,
        ),
        ai,
        workers,
        SettingsCapabilities(managed_models=True, study=study),
    )
    qtbot.addWidget(dialog)
    dialog.show()
    assert "/enterprise/" in dialog._enterprise.text()
    assert dialog._share.isChecked()
    capture(dialog, "settings")
    dialog._share.click()
    assert study.choice is False and ResponseStudy(study.session, app_paths.config).choice is False
    assert dialog._tabs.count() == 3
    for tab in (SettingsTab.CONVERSATION, SettingsTab.ML_WORKERS, SettingsTab.AI):
        dialog.show_tab(tab)
        assert find_control(dialog, "settings.shortcuts.send", QKeySequenceEdit).isVisible()
    for hidden in ("settings.llm.provider.selector", "settings.knowledge.ocr.setup", "settings.embedding.model",
                   "settings.ml-workers.add-ssh", "settings.llm.default-model", "settings.voice.model",
                   "settings.ai.provider.transcription-models"):
        assert not find_controls(dialog, hidden, QWidget)
    qtbot.keyClick(dialog._shortcut_settings.alternate_editor, Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
    dialog._save_button.click()
    assert ConversationShortcuts.load(app_paths.config / SHORTCUT_SETTINGS_FILE).alternate == "Alt+Return"
    dialog.show_tab(SettingsTab.VOICE)
    dialog._voice_settings.terms_editor.setPlainText("Xenix\n复购率")
    assert dialog._save_button.isVisible() and dialog._save_button.isEnabled()
    dialog._save_button.click()
    assert VoiceVocabulary.load(app_paths.config / VOCABULARY_FILE).terms == ["Xenix", "复购率"]
    assert not dialog._save_button.isEnabled()
    dialog.show_tab(SettingsTab.SHORTCUTS)
    assert all(path.read_text() == "invalid settings" for path in (ai.settings_path, workers.settings_path))
    assert find_control(dialog, "settings.general.language", QComboBox).isVisible()
    assert find_control(dialog, "settings.about.open", QPushButton).isVisible()
    titles = find_control(dialog, "settings.general.automatic-titles", QCheckBox)
    assert titles.isVisible() and titles.isChecked()
    titles.click()
    assert (app_paths.config / AUTOMATIC_TITLES_OFF_FILE).exists()
    titles.click()
    assert not (app_paths.config / AUTOMATIC_TITLES_OFF_FILE).exists()
    dialog.shutdown()


def test_reprice_expiry_closing_and_closed_orders(qtbot, desktop, monkeypatch):
    backend, session, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    backend.get("/v1/catalog", "available")
    find_control(dialog, "account.store", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    backend.respond("POST", "/v1/orders", sample("POST /v1/orders", "quote_changed"), status=409)
    find_controls(dialog, "account.buy", QPushButton)[0].click()
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert not find_controls(dialog, "account.buy", QWidget) and dialog.message.text()
    backend.get("/v1/catalog", "available")
    dialog.refresh.click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    pending = sample("POST /v1/orders", "pending") | {"expiresAt": instant(-1)}
    backend.respond("POST", "/v1/orders", pending)
    find_controls(dialog, "account.buy", QPushButton)[0].click()
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None)
    assert not find_controls(dialog, "account.payment-qr", QWidget)
    capture(dialog, "expired")
    path = "/v1/orders/" + pending["id"]
    backend.respond("POST", path + "/close", pending | {"status": "closing", "payment": None})
    monkeypatch.setattr("xenix.ui.consumer_account.confirm_action", lambda *args, **kwargs: True)
    find_control(dialog, "account.cancel-order", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order.status == "closing")
    assert dialog._poll.isActive() and not find_controls(dialog, "account.cancel-order", QWidget)
    backend.respond("GET", path, pending | {"status": "closed", "payment": None})
    dialog.refresh.click()
    qtbot.waitUntil(lambda: dialog.order.status == "closed")
    assert not dialog._poll.isActive() and not session.checkout_keys


def test_checkout_keeps_amount_and_waits_for_fulfillment_before_showing_credits(qtbot, desktop, monkeypatch):
    monkeypatch.setattr("xenix.ui.consumer_notices.SUPPORT_EMAIL", "help@example.org")
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    backend.get("/v1/catalog", "available")
    find_control(dialog, "account.store", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == STORE)
    order = sample("POST /v1/orders", "pending") | {"createdAt": instant(-10), "expiresAt": instant(600)}
    backend.respond("POST", "/v1/orders", order)
    find_controls(dialog, "account.buy", QPushButton)[0].click()
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None)
    path = "/v1/orders/" + order["id"]
    price = f"¥{order['quote']['amount'] / 100:.2f}"
    support = find_control(dialog, "account.support", QLabel)
    assert support.isVisible() and "mailto:help@example.org" in support.text() and order["id"] in support.text()
    for state, expected in (("paid", "已付款，积分发放中"), ("fulfilled", "积分已到账")):
        backend.respond("GET", path, order | {"status": state, "payment": None})
        if state == "fulfilled":
            backend.balance()
        dialog.refresh.click()
        qtbot.waitUntil(lambda expected_state=state: dialog.order.status == expected_state and dialog.refresh.isEnabled())
        assert not dialog.payment_mark.isVisible() and not find_controls(dialog, "account.payment-qr", QWidget)
        assert find_control(dialog, "account.order-status", QLabel).text() == expected
        assert support.isVisible() and order["id"] in support.text()
        assert any(price in label.text() for label in dialog.view.widget().findChildren(QLabel))


@pytest.mark.parametrize(("days", "validity"), [(365, "365 天有效"), (90, "90 天有效"), (None, "长期有效")])
def test_jinshuju_receipt_shows_purchased_terms_without_reopening_checkout(qtbot, desktop, days, validity):
    backend, _, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    order = sample("GET /v1/orders/{id}", "fulfilled")
    order = order | {"quote": order["quote"] | {"channels": ["jinshuju"], "validDays": days}}
    backend.respond("GET", "/v1/orders", {"items": [order], "nextCursor": None})
    find_control(dialog, "account.orders", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == ORDERS)
    backend.respond("GET", "/v1/orders/" + order["id"], order)
    backend.balance()
    find_control(dialog, "account.view-order", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None and dialog.wallet is not None and dialog.refresh.isEnabled())
    labels = dialog.view.widget().findChildren(QLabel)
    assert any(dialog.tr("Jinshuju") in line.text() for line in labels)
    assert {"积分有效期", validity} <= {label.text() for label in labels if label.isVisible()}
    assert not find_controls(dialog, "account.open-checkout", QPushButton)
    number = find_control(dialog, "account.order-id", QLabel)
    assert number.isVisible() and number.text() == order["id"]
    old = QApplication.clipboard().text()
    try:
        find_control(dialog, "account.copy-order-id", QPushButton).click()
        assert QApplication.clipboard().text() == order["id"]
    finally:
        QApplication.clipboard().setText(old)


def test_paid_and_refunds_refresh_the_wallet_and_never_expose_a_payment_code(qtbot, desktop):
    backend, session, dialog, _ = desktop
    sign_in(qtbot, backend, dialog)
    backend.get("/v1/wallet")
    entry = ConsumerAccountButton(session, lambda _: None)
    qtbot.addWidget(entry)
    entry.show()
    sidebar = find_control(entry, "workbench.account.balance", QLabel)
    qtbot.waitUntil(sidebar.isVisible)
    order = sample("GET /v1/orders/{id}", "paid")
    backend.respond("GET", "/v1/orders", {"items": [order], "nextCursor": None})
    find_control(dialog, "account.orders", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.loaded == ORDERS)
    path = "/v1/orders/" + order["id"]
    backend.respond("GET", path, order)
    find_control(dialog, "account.view-order", QPushButton).click()
    qtbot.waitUntil(lambda: dialog.order is not None)
    assert dialog.order.status == "paid" and dialog._poll.isActive()
    backend.respond("GET", path, {}, status=503)
    dialog.refresh.click()
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert dialog._poll.isActive()
    for status, available in [("fulfilled", 250), ("refund_pending", 150), ("refunded", 150)]:
        update = sample("GET /v1/orders/{id}", status) | {"id": order["id"], "quote": order["quote"]}
        backend.respond("GET", path, update)
        backend.get("/v1/me")
        backend.get("/v1/wallet", available=available)
        dialog.refresh.click()
        qtbot.waitUntil(lambda expected=status: dialog.order.status == expected and dialog.refresh.isEnabled())
        assert dialog.wallet.available == available and not find_controls(dialog, "account.payment-qr", QWidget)
        assert dialog._poll.isActive() == (status == "refund_pending")
        assert dialog.isVisible() and sidebar.text() == f"{available} 积分"
    capture(dialog, "refunded")


def test_account_entry_keeps_the_balance_current_without_overlapping_requests(qtbot, desktop):
    backend, session, dialog, _store = desktop
    opened = []
    entry = ConsumerAccountButton(session, opened.append)
    qtbot.addWidget(entry)
    entry.show()
    balance = find_control(entry, "workbench.account.balance", QLabel)
    assert not balance.isVisible()
    backend.get("/v1/wallet")
    sign_in(qtbot, backend, dialog)
    qtbot.waitUntil(lambda: balance.text() == f"{sample('GET /v1/wallet')['available']:,} 积分")
    assert balance.isVisible() and balance.geometry().right() < entry.width()
    backend.get("/v1/wallet", available=1100)
    backend.get("/v1/wallet", available=1050)
    entry.refresh_balance()
    entry.refresh_balance()
    entry.refresh_balance()
    qtbot.waitUntil(lambda: balance.text() == "1,050 积分")
    backend.get("/v1/wallet", available=900)
    entry.click()
    assert opened == [entry.window()]
    qtbot.waitUntil(lambda: balance.text() == "900 积分")
    assert [call.path for call in backend.calls].count("/v1/wallet") == 5
    backend.get("/v1/wallet", available=-0.002003)
    entry.refresh_balance()
    qtbot.waitUntil(lambda: balance.text() == "≈0 积分")


def test_saved_login_can_be_removed_offline_or_retried(qtbot, desktop):
    backend, session, dialog, store = desktop
    entry = ConsumerAccountButton(session, lambda _: None)
    qtbot.addWidget(entry)
    balance = find_control(entry, "workbench.account.balance", QLabel)
    assert entry.text() == "登录"
    credential = Credential(sample("GET /v1/me")["id"], "c" * 43)
    for retry in (False, True):
        store.current = credential
        backend.respond("GET", "/v1/me", {}, status=503)
        session.restore()
        assert entry.text() == "正在登录…"
        qtbot.waitUntil(lambda: session.notice == "restore_failed")
        assert entry.text() == "登录"
        assert not session.active and store.read() == credential
        capture(dialog, "recovery")
        if retry:
            backend.get("/v1/me")
            backend.balance()
            backend.get("/v1/wallet")
            dialog.auth.retry.click()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            assert session.active.account.id == credential.account_id
            assert entry.text() == "我的账号"
            qtbot.waitUntil(lambda: not balance.isHidden())
            assert balance.text() == f"{sample('GET /v1/wallet')['available']:,} 积分"
            session.clear()
            assert entry.text() == "登录" and balance.isHidden()
        else:
            dialog.auth.forget.click()
            assert not store.read() and session.notice == "signout_offline"


def test_managed_rebuild_only_preselects_the_local_keyword_index(desktop, qtbot):
    from xenix.services.knowledge_index_service import KnowledgeIndexOverview
    from xenix.ui.knowledge_index_ui import KnowledgeIndexRebuildDialog

    _, _, owner, _ = desktop
    dialog = KnowledgeIndexRebuildDialog(None, owner, managed_models=True)
    qtbot.addWidget(dialog)
    for online in (True, False):
        dialog._status = KnowledgeIndexOverview("ready", "needs_rebuild", online, 100, 5, None, None, None)
        dialog._render_status(reset_selection=True)
        assert dialog._text_vector_checkbox.isEnabled() == online
        assert not dialog._text_vector_checkbox.isChecked() and dialog._keyword_checkbox.isChecked()
        assert "Xenix AI" in dialog._summary.text()


def test_back_from_legacy_claim_clears_password_and_allows_one_time_sms_login(qtbot, desktop):
    backend, session, dialog, store = desktop
    auth = dialog.auth
    auth.address.setText("alice@example.com")
    path = challenge(backend)
    auth.send.click()
    qtbot.waitUntil(auth.code.isVisible)
    backend.respond("POST", path, sample("POST " + VERIFY, "legacy_claim_required"), status=409)
    auth.code.setText("123456")
    auth.submit.click()
    qtbot.waitUntil(auth.password.isVisible)
    auth.password.setText("synthetic-password")
    auth.cancel.click()
    assert not auth.password.text() and not auth.code.text() and not auth.password.isVisible()
    auth.address.setText("13800000000")
    path = challenge(backend, "sms")
    auth.send.click()
    qtbot.waitUntil(auth.code.isVisible)
    backend.respond("POST", path, sample("POST " + VERIFY, "signed_in"))
    backend.get("/v1/me")
    backend.balance()
    auth.remember.setChecked(False)
    auth.code.setText("654321")
    auth.submit.click()
    qtbot.waitUntil(lambda: dialog.loaded == WALLET)
    assert backend.calls[3].data == {"code": "654321"}
    assert session.active and store.read() is None


def test_answer_review_links_actions_and_stops_immediately_on_opt_out(qtbot, desktop, app_paths):
    from uuid import uuid4

    from xenix.services.agent.chatbot_events import ChatbotEvent
    from xenix.services.agent.contracts import SubmitUserTurnInput

    backend, session, dialog, _ = desktop
    study = ResponseStudy(session, app_paths.config)
    sign_in(qtbot, backend, dialog)
    assert study.choice is True
    for _ in range(5):
        backend.respond("POST", "/v1/response-events", status=204)
    request = SubmitUserTurnInput(thread_id=1, text="上个月怎么样", fq_model_key="xenix-cloud/flash")
    events = [
        ChatbotEvent(id="old", kind="text", author="assistant", text="earlier", source_message_ids=[1]),
        ChatbotEvent(id="new", kind="text", author="user", source_message_ids=[2]),
        ChatbotEvent(id="step", kind="tool", author="tool", tool_result_value="private"),
        ChatbotEvent(id="answer", kind="text", author="assistant", text="增长了", source_message_ids=[3]),
    ]
    turn = str(uuid4())
    study.begin("a", turn, 1, None, queued=False)
    study.activity("a")
    study.finish("a", request, events, visible=True)
    study.action(1, 1, "copied")
    study.action(1, 2, "copied")
    study.action(1, 3, "copied")
    study.action(1, "step", "opened_work")
    study.begin("b", str(uuid4()), 1, 2, queued=False)
    study.finish("b", request, [], visible=False, stopped=True)
    study.begin("c", str(uuid4()), 1, None, queued=False)
    study.select(False)
    study.finish("c", request, events, visible=True)
    study.select(True)
    study.action(1, 3, "copied")
    qtbot.waitUntil(lambda: not session._pending)
    calls = [c for c in backend.calls if c.path == "/v1/response-events"]
    assert len(calls) == 5
    assert all(c.headers["authorization"].startswith("Bearer ") for c in calls)
    by_action = {c.data["action"]: c.data for c in calls}
    assert {name for name, event in by_action.items() if event["turnId"] == turn} == {
        "completed", "copied", "opened_work", "revised",
    }
    assert by_action["stopped"]["response"]["previousTurnId"] == turn
    response = by_action["completed"]["response"]
    assert response["tools"] == 1 and response["firstActivityMs"] is not None
    assert response["answer"] == "增长了" and response["prompt"] == request.text
    assert "private" not in str(calls) and "earlier" not in str(calls)


@pytest.fixture
def model_gateway():
    with loopback() as gateway:
        yield gateway


def test_consumer_model_selection(qtbot, chinese_ui, model_gateway):
    choices = [
        dict(label="DeepSeek-V4.1-Flash", priceLevel=1, icon="deepseek", description="适合日常问数、整理数据和快速对比。"),
        dict(label="Qwen4-Max", priceLevel=4, icon="qwen", description="适合结合多份数据，分析变化背后的原因。"),
        dict(label="Model-C", priceLevel=2, icon="generic", description="快速整理资料。"),
        dict(label="Model-D", priceLevel=5, icon="generic", description="深入分析复杂问题。"),
    ]
    session = ConsumerSession(model_gateway.url)
    profile = models.MeResponse.model_validate(sample("GET /v1/me") | {
        "chatModels": [c["label"] for c in choices[:2]], "chatModelOptions": choices[:2],
    })
    session.active = AccountSession(profile, "z" * 43)
    view = ThreadDetailView()
    qtbot.addWidget(view)
    view.resize(760, 460)
    view.show()
    service = ConsumerLLMService(session)
    selection = ConversationModelSelection(None, service, view)
    selection.refresh(None, True)
    picker = view.composer.model_picker
    picked = []
    view.model_selected.connect(picked.append)

    def open_menu():
        picker.showPopup()
        menu = picker.view()
        qtbot.waitUntil(menu.isVisible)
        return menu

    def choose_more():
        menu = picker.view()
        point = menu.visualRect(menu.model().index(picker.count() - 1, 0)).center()
        qtbot.mouseClick(menu.viewport(), Qt.MouseButton.LeftButton, pos=point)
        qtbot.waitUntil(lambda: isinstance(QApplication.activeModalWidget(), ModelCatalog))
        return QApplication.activeModalWidget()

    menu = open_menu()
    assert [picker.itemText(i) for i in range(picker.count())] == ["DeepSeek-V4.1-Flash", "Qwen4-Max", "更多"]
    assert [picker.itemData(i, PRICE) for i in (0, 1)] == [1, 4]

    def check_name(row):
        index = menu.model().index(row, 0)
        assert_readable_name(menu.viewport().grab(menu.visualRect(index)).toImage(), index.data())

    check_name(1)
    capture(menu.window(), "model-quick")
    dialog = choose_more()
    assert dialog.listing.count() == 2
    assert not dialog.listing.item(0).icon().isNull()
    capture(dialog, "model-catalog")
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    assert not picked and picker.currentData() == service.default_fq_model_key()
    menu = open_menu()
    qtbot.mouseClick(menu.viewport(), Qt.MouseButton.LeftButton, pos=menu.visualRect(menu.model().index(1, 0)).center())
    assert picked == ["xenix-cloud/Qwen4-Max"]
    session.models_changed.connect(lambda: selection.refresh(None, True))
    session.update_profile(models.MeResponse.model_validate(sample("GET /v1/me") | {
        "chatModels": [c["label"] for c in choices], "chatModelOptions": [choices[1], choices[2], choices[0], choices[3]],
    }))
    assert picker.currentText() == "Qwen4-Max"
    menu = open_menu()
    visible = [picker.itemText(i) for i in range(picker.count()) if not menu.isRowHidden(i)]
    assert visible == ["Qwen4-Max", "Model-C", "DeepSeek-V4.1-Flash", "更多"]
    check_name(2)
    assert service.default_fq_model_key() == "xenix-cloud/DeepSeek-V4.1-Flash"
    dialog = choose_more()
    target = dialog.listing.item(1)
    qtbot.mouseClick(dialog.listing.viewport(), Qt.MouseButton.LeftButton,
                     pos=dialog.listing.visualItemRect(target).center())
    assert picked == ["xenix-cloud/Qwen4-Max", "xenix-cloud/Model-C"]
    assert view.selected_fq_model_key() == "xenix-cloud/Model-C"
    open_menu()
    dialog = choose_more()
    target = dialog.listing.item(3)
    qtbot.mouseClick(dialog.listing.viewport(), Qt.MouseButton.LeftButton,
                     pos=dialog.listing.visualItemRect(target).center())
    assert picked[-1] == "xenix-cloud/Model-D"
    assert picker.currentText() == "Model-D"
    model_gateway.respond("POST", CHAT, sample("POST " + CHAT, "json"))
    service.complete(fq_model_key=view.selected_fq_model_key(),
                     messages=[ProviderMessage(role="user", content="hello")], tools=[])
    assert model_gateway.calls[0].data["model"] == "Model-D"
    session.shutdown()
