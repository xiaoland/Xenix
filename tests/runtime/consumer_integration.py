"""Explicit loopback acceptance. Run only with the dedicated test PostgreSQL and backend dependencies.

QT_QPA_PLATFORM=offscreen pdm run pytest --direct tests/runtime/consumer_integration.py -s
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from PySide6.QtCore import QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from scripts.ui_lab.driver import configure_scenario_application
from scripts.ui_lab.registry import get_scenario
from tests.support.paths import PROJECT_ROOT
from tests.support.ui_queries import find_control, find_controls
from xenix.app import build_main_window
from xenix.consumer import ConsumerSession
from xenix.i18n import write_saved_locale
from xenix.ui.consumer_account import METHODS, ORDERS, SECURITY, STORE, USAGE, WALLET, ConsumerAccountDialog


@contextmanager
def isolated_backend():
    # Only the backend's isolated entry point may choose a database and own its teardown.
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    # Vite otherwise exits on stdin EOF before the database cleanup finishes.
    env = {**os.environ, "XENIX_TEST_PORT": str(port), "CI": "true"}
    env.pop("XENIX_TEST_ADMIN_TOKEN", None)
    origin = f"http://127.0.0.1:{port}"
    # Closing a pipe also works on Windows, where Popen.terminate bypasses Node's cleanup.
    shutdown = "process.stdin.resume();process.stdin.on('end',()=>process.emit('SIGINT'))"
    command = [
        "node", "--import", "data:text/javascript," + quote(shutdown),
        "node_modules/vite-node/dist/cli.mjs", "scripts/dev-isolated.ts",
    ]
    with subprocess.Popen(
        command, cwd=PROJECT_ROOT / "backend", env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8",
    ) as server:
        try:
            for line in server.stdout:
                if origin in line and "xenix_credits_test_" in line:
                    print(line.strip())
                    break
            else:
                raise RuntimeError("The isolated loopback backend did not start.")
            yield origin, port
        finally:
            server.stdin.close()
            result = server.stdout.read()
            print(result.strip())
            assert server.wait(timeout=20) == 0 and "已清理联调库" in result


def control(port, path, body=None):
    # Controls live solely in this test driver, outside the desktop API/session.
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "GET" if body is None else "POST", "/__dev/" + path,
            None if body is None else json.dumps(body), {"Content-Type": "application/json"},
        )
        with conn.getresponse() as response:
            assert response.status in (200, 204)
            if response.status == 200:
                return json.loads(response.read())
    finally:
        conn.close()


def _capture(widget, name):
    if directory := os.environ.get("XENIX_CONSUMER_SCREENSHOTS"):
        Path(directory).mkdir(parents=True, exist_ok=True)
        QApplication.processEvents()
        assert widget.grab().save(str(Path(directory) / f"live-{name}.png"))


def test_isolated_consumer_desktop(qapp, qtbot, app_paths, monkeypatch):
    assert QApplication.platformName() == "offscreen"
    if sys.platform == "win32":
        configure_scenario_application(qapp, get_scenario("chat.empty"))
    write_saved_locale(app_paths, "zh_CN")
    with isolated_backend() as (origin, port):
        session = ConsumerSession(origin)
        handles = []
        app, window = build_main_window(show_splash=False, consumer_session=session, on_services_ready=handles.append)
        monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
        composer = window._thread_detail_view.composer
        errors = []
        window._chat_workspace.harness_failed.connect(errors.append)

        def account(trigger, action):
            def interact():
                dialog = app.activeModalWidget()
                try:
                    assert isinstance(dialog, ConsumerAccountDialog)
                    action(dialog)
                except BaseException as error:
                    errors.append(error)
                finally:
                    if dialog:
                        dialog.close()

            QTimer.singleShot(0, interact)
            trigger()
            if errors:
                raise errors[0]

        def checkout(dialog):
            auth = dialog.auth
            _capture(dialog, "login")
            auth.address.setText("desktop@example.com")
            auth.send.click()
            qtbot.waitUntil(auth.code.isVisible)
            delivered = control(port, "auth/outbox/" + auth.challenge.challengeId)
            auth.code.setText(delivered["code"])
            auth.submit.click()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            before = dialog.wallet.available
            _capture(dialog, "wallet")
            find_control(dialog, "account.store", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == STORE)
            _capture(dialog, "catalog")
            index = next(i for i, value in enumerate(dialog.quotes) if value.kind == "pack")
            quote = dialog.quotes[index]
            find_controls(dialog, "account.buy", QPushButton)[index].click()
            qtbot.waitUntil(lambda: dialog.order is not None)
            assert dialog.order.status == "pending_payment"
            assert not find_control(dialog, "account.payment-qr", QLabel).pixmap().isNull()
            _capture(dialog, "qr")
            order_id = dialog.order.id
            control(port, "payments/wechat", {"action": "payment", "result": "paid", "orderId": order_id})
            qtbot.waitUntil(lambda: dialog.wallet is not None and dialog.wallet.available == before + quote.credits, timeout=30000)
            assert dialog.order.status == "fulfilled"
            _capture(dialog, "paid")
            find_control(dialog, "account.done", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            find_control(dialog, "account.orders", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == ORDERS)
            assert dialog.orders[0].id == order_id and dialog.orders[0].status == "fulfilled"
            _capture(dialog, "orders")
            dialog.back.click()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            print(f"订单履约已核对，余额 {before} → {dialog.wallet.available}")
            find_control(dialog, "account.security", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == SECURITY)
            _capture(dialog, "security-home")
            find_control(dialog, "account.methods", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == METHODS)
            find_control(dialog, "account.bind", QPushButton).click()
            auth.address.setText("13800000000")
            auth.send.click()
            qtbot.waitUntil(auth.code.isVisible)
            auth.code.setText(control(port, "auth/outbox/" + auth.challenge.challengeId)["code"])
            auth.submit.click()
            qtbot.waitUntil(lambda: len(dialog.identities) == 2 and dialog.refresh.isEnabled())
            _capture(dialog, "security")
            index = next(i for i, method in enumerate(dialog.identities) if method.kind == "sms")
            find_controls(dialog, "account.unlink", QPushButton)[index].click()
            auth.method.setCurrentIndex(auth.method.findData("email"))
            auth.send.click()
            qtbot.waitUntil(lambda: auth._reply is None)
            if auth._retry_at:
                _capture(dialog, "cooldown")
                qtbot.waitUntil(auth.send.isEnabled, timeout=35000)
                auth.send.click()
            qtbot.waitUntil(auth.code.isVisible)
            auth.code.setText(control(port, "auth/outbox/" + auth.challenge.challengeId)["code"])
            auth.submit.click()
            qtbot.waitUntil(lambda: len(dialog.identities) == 1 and dialog.refresh.isEnabled())
            assert dialog.identities[0].kind == "email"
            print("短信绑定、邮箱复验与解绑通过")

        def usage(dialog):
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            find_control(dialog, "account.usage", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == USAGE)
            item = dialog.usage[0]
            assert item.operation == "chat" and item.outcome == "completed" and item.state == "settled"
            print(f"对话已结算，扣费 {item.charged}，余额 {dialog.wallet.available}")
            _capture(dialog, "usage")
            dialog.back.click()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            find_control(dialog, "account.store", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == STORE)
            index = next(i for i, value in enumerate(dialog.quotes) if value.kind == "plan")
            find_controls(dialog, "account.buy", QPushButton)[index].click()
            qtbot.waitUntil(lambda: dialog.order is not None)
            control(port, "payments/wechat", {"action": "payment", "result": "pay_on_close", "orderId": dialog.order.id})
            monkeypatch.setattr("xenix.ui.consumer_account.confirm_action", lambda *args, **kwargs: True)
            find_control(dialog, "account.cancel-order", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.order.status == "fulfilled" and dialog.refresh.isEnabled(), timeout=30000)
            assert session.active.account.planPeriods
            _capture(dialog, "plan-order")
            find_control(dialog, "account.done", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            _capture(dialog, "plan-wallet")
            print(f"支付与取消竞态已核对，套餐周期已生效，余额 {dialog.wallet.available}")
            first_id = session.active.account.id
            dialog.profile.click()
            find_control(dialog, "account.sign-out", QPushButton).click()
            assert session.active is None
            qtbot.waitUntil(lambda: not session._pending)
            assert session.notice == ""

            # Stand in for the external browser and the local identity provider.
            opened = []
            monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
            auth = dialog.auth
            auth.wechat.click()
            qtbot.waitUntil(lambda: bool(opened))
            assert opened[0].startswith(origin + "/")
            state, = parse_qs(urlsplit(opened[0]).query)["state"]
            auth.submit.click()
            qtbot.waitUntil(auth.submit.isEnabled)
            assert session.active is None
            authorization = control(port, "auth/wechat/authorize", {
                "state": state, "result": "approved", "subject": "desktop-second-account",
            })
            callback = authorization["callbackUrl"]
            assert callback.startswith(origin + "/v1/auth/wechat/callback?")
            browser = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                browser.request("GET", callback.removeprefix(origin))
                with browser.getresponse() as response:
                    assert response.status == 200
            finally:
                browser.close()
            qtbot.waitUntil(lambda: dialog.loaded == WALLET)
            assert session.active.account.id != first_id
            assert not session.active.account.planPeriods and not dialog.orders and not dialog.usage
            assert dialog.wallet.available == 10
            _capture(dialog, "second-account")
            print("微信授权轮询、换号投影隔离通过")

            before = dialog.wallet.available
            embeddings = handles[0].agent.embedding
            assert embeddings.embed_texts(["样例 A", "样例 B"]).vectors == ((0.1, 0.2), (0.1, 0.2))
            find_control(dialog, "account.usage", QPushButton).click()
            qtbot.waitUntil(lambda: dialog.loaded == USAGE)
            vector_use, = dialog.usage
            assert vector_use.operation == "embedding" and vector_use.state == "settled"
            assert vector_use.outcome == "completed"
            _capture(dialog, "embedding-usage")
            find_control(dialog, "account.back", QPushButton).click()
            qtbot.waitUntil(dialog.refresh.isEnabled)
            assert before - dialog.wallet.available == vector_use.charged == 1
            print("嵌入请求、用量和余额核对通过")
            dialog.profile.click()
            find_control(dialog, "account.sign-out", QPushButton).click()
            qtbot.waitUntil(lambda: not session._pending)
            assert session.active is None and not session.notice

        try:
            assert isinstance(composer.model_picker, QLabel) and composer.model_picker.text() == "Xenix AI"
            assert session.credentials is None
            draft = "请简短回复以验证本地联调。"
            composer.editor.setPlainText(draft)
            account(composer.send_button.click, checkout)
            assert composer.editor.toPlainText() == draft and window.conversation_thread_id is None
            composer.send_button.click()
            qtbot.waitUntil(lambda: window.conversation_idle, timeout=30000)
            assert not errors, errors
            snapshot = handles[0].agent.harness.get_thread_snapshot(window.conversation_thread_id)
            assert snapshot.messages[-1].text == "本地联调回复"
            _capture(window, "chat")
            account(find_control(window, "workbench.account", QPushButton).click, usage)
            assert handles[0].agent.harness.get_thread_snapshot(window.conversation_thread_id).messages
        finally:
            window.close()
            app.processEvents()
