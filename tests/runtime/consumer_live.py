"""The automatic journey connects only to local services."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import os
from pathlib import Path
import json
import sys
import wave
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import TypedDict

    import pytest
    from pytestqt.qtbot import QtBot

    from xenix.application_services import ApplicationServices
    from xenix.config import AppPaths
    from xenix.services.agent.contracts import ChatSession
    from xenix.services.llm.conversation_models import ConversationSnapshot
    from xenix.ui.main_window import MainWindow

    class Pack(TypedDict):
        amount: int
        credits: int

    class Catalog(TypedDict):
        signup: int
        packs: list[Pack]

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton

from tests.support.ui_queries import find_control, find_controls
from xenix.app import build_main_window
from xenix.consumer import ConsumerSession
from xenix.consumer_api import operations as api
from xenix.consumer_transcription import ConsumerTranscriber
from xenix.edition import AUTOMATIC_TITLES_OFF_FILE
from xenix.i18n import write_saved_locale
from xenix.ui.consumer_account import ConsumerAccountDialog
from xenix.ui.consumer_account_widgets import STORE, WALLET
from xenix.ui.settings import SettingsDialog, SettingsTab


def report(message: str) -> None:
    print(f"JOURNEY {message}", flush=True)


def request[T](session: ConsumerSession, bot: QtBot, op: api.Request[T]) -> T:
    results: list[T] = []
    errors: list[str] = []
    session.send(op, results.append, errors.append)
    bot.waitUntil(lambda: bool(results or errors), timeout=25_000)
    if errors:
        raise RuntimeError(errors[0])
    return results[0]


def sign_in(dialog: ConsumerAccountDialog, bot: QtBot, address: str, attended: bool) -> datetime:
    from infra.consumer.ops.inbox import LoginInbox

    inbox = None if attended else LoginInbox(os.environ["EMAIL_SENDER"], address)
    auth = dialog.auth
    auth.address.setText(address)
    auth.remember.setChecked(False)
    auth.send.click()
    bot.waitUntil(lambda: auth.code.isVisible() or bool(auth._error), timeout=22_000)
    if auth._error:
        raise RuntimeError("Delivery failed: " + auth._error)
    assert auth.challenge is not None, "验证码输入框已显示，未获得登录挑战"
    retry_at = datetime.fromisoformat(auth.challenge.retryAt)
    report(f"登录挑战 {auth.challenge.challengeId}，下次可发码时间 {auth.challenge.retryAt}")
    if attended:
        report("请在 Xenix 窗口内完成短信验证")
        dialog.raise_()
        dialog.activateWindow()
        auth.code.setFocus()
    else:
        assert inbox is not None
        auth.code.setText(inbox.receive())
        report(f"IMAP 收到新的 Cloudflare 登录邮件，UID 与回执 {inbox.candidates}")
        auth.submit.click()
    bot.waitUntil(lambda: dialog.loaded == WALLET, timeout=295_000 if attended else 24_000)
    assert dialog.wallet is not None, "钱包视图已打开，未收到余额"
    report(f"已使用桌面登录并加载钱包，余额 {dialog.wallet.available}")
    return retry_at


def checkout(dialog: ConsumerAccountDialog, bot: QtBot, packs: list[Pack] | None, attended: bool) -> None:
    session = dialog.session
    initial = dialog.wallet
    assert initial is not None, "购买前缺少钱包余额"
    find_control(dialog, "account.store", QPushButton).click()
    bot.waitUntil(lambda: dialog.loaded == STORE, timeout=20_000)
    if packs:
        expected = sorted((p["amount"], p["credits"]) for p in packs)
        assert sorted((q.amount, q.credits) for q in dialog.quotes) == expected
    quote = min(dialog.quotes, key=lambda q: q.amount)
    assert quote.currency == "CNY" and "jinshuju" in quote.channels
    if attended:
        assert quote.amount == int(os.environ["XENIX_PAYMENT_FEN"])
    find_controls(dialog, "account.buy", QPushButton, reference=quote.quoteId)[0].click()
    find_control(dialog, "account.confirm-purchase", QPushButton).click()
    bot.waitUntil(lambda: dialog.order is not None, timeout=20_000)
    order = dialog.order
    assert order is not None, "未取得新建订单"
    report(f"订单 {order.id}，状态 {order.status}，金额 {order.quote.amount} 分，积分 {order.quote.credits}")
    assert order.status == "pending_payment" and order.quote == quote
    assert order.payment and order.payment.codeUrl.endswith(order.id.replace("-", ""))
    qr = find_control(dialog, "account.payment-qr", QLabel)
    assert qr.isVisible() and not qr.pixmap().isNull()
    assert find_control(dialog, "account.open-checkout", QPushButton).isVisible()
    if not attended:
        request(session, bot, api.close_order(id=order.id))
        assert request(session, bot, api.get_order(id=order.id)).status in {"closing", "closed"}
        assert request(session, bot, api.get_wallet()).available == initial.available
        report("已在临时数据库创建订单、生成金数据格式二维码并申请关闭，未联系商户，余额未变")
        return
    report("请在桌面端扫码付款一次")
    if dest := os.environ.get("XENIX_CHECKOUT_QR"):
        assert qr.pixmap().save(dest)
    bot.waitUntil(lambda: dialog.order is not None and dialog.order.status == "fulfilled" and dialog.wallet is not None, timeout=900_000)
    assert dialog.order is not None and dialog.wallet is not None
    assert dialog.order.id == order.id
    assert dialog.wallet.available == initial.available + quote.credits
    assert dialog.wallet.buckets.purchase == initial.buckets.purchase + quote.credits
    for _ in range(2):
        assert request(session, bot, api.get_order(id=order.id)).status == "fulfilled"
        assert request(session, bot, api.get_wallet()).available == dialog.wallet.available
    report("真实支付已自动到账，重复查询余额不变")


def voice(session: ConsumerSession, bot: QtBot) -> str:
    source = Path(__file__).parents[1] / "fixtures/consumer/sales.wav"
    with wave.open(str(source), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 16000)
        results: list[str] = []
        errors: list[str] = []
        stream = ConsumerTranscriber(session).open(lambda: "销售收入")
        timer = QTimer()
        def send() -> None:
            if data := audio.readframes(1600):
                stream.send(data)
            else:
                timer.stop()
                stream.finish()
        stream.finished.connect(results.append)
        stream.failed.connect(errors.append)
        timer.timeout.connect(send)
        timer.start(100)
        try:
            bot.waitUntil(lambda: bool(results or errors), timeout=45_000)
        finally:
            timer.stop()
        if errors:
            raise RuntimeError("Voice failed: " + errors[0])
        report(f"桌面端收到合成语音转写 {results[0]!r}")
        assert "销售" in results[0] and "收入" in results[0]
        return results[0]


def title_setting(window: MainWindow, bot: QtBot, paths: AppPaths, enabled: bool) -> None:
    window._open_settings(tab=SettingsTab.SHORTCUTS)
    dialog = next(w for w in QApplication.topLevelWidgets() if isinstance(w, SettingsDialog) and w.isVisible())
    toggle = find_control(dialog, "settings.general.automatic-titles", QCheckBox)
    if toggle.isChecked() != enabled:
        toggle.click()
    assert toggle.isChecked() == enabled
    assert (paths.config / AUTOMATIC_TITLES_OFF_FILE).exists() != enabled
    dialog.close()
    bot.waitUntil(lambda: not dialog.isVisible())


def analyze(window: MainWindow, harness: ChatSession, bot: QtBot, prompt: str, expected: str,
            path: Path | None = None) -> ConversationSnapshot:
    report(f"提交分析 {prompt!r}，附件 {path.name if path else '无'}，预期包含 {expected!r}")
    failed: list[object] = []
    window._chat_workspace.harness_failed.connect(failed.append)
    composer = window._thread_detail_view.composer
    if path:
        composer.add_local_files([str(path)])
    composer.editor.setPlainText(prompt)
    bot.waitUntil(composer.send_button.isEnabled, timeout=30_000)
    composer.send_button.click()
    def complete() -> bool:
        if failed:
            if isinstance(failed[0], BaseException):
                raise failed[0]
            raise RuntimeError(f"Analysis failed {failed[0]!r}, code={getattr(failed[0], 'error_code', '')}")
        if window.conversation_thread_id is None or not window.conversation_idle:
            return False
        rows = harness.get_thread_snapshot(window.conversation_thread_id).messages
        return bool(rows and rows[-1].kind == "assistant")
    bot.waitUntil(complete, timeout=180_000)
    assert window.conversation_thread_id is not None, "分析结束时缺少会话编号"
    snapshot = harness.get_thread_snapshot(window.conversation_thread_id)
    answer = snapshot.messages[-1].text
    report(f"会话 {snapshot.usage_id}，桌面回答 {answer!r}")
    assert answer is not None and expected in answer.replace(",", ""), f"Expected {expected!r} in {answer!r}"
    return snapshot


def metered(session: ConsumerSession, bot: QtBot, calls: set[str], balance: float, required: set[str], *,
            conversation: ConversationSnapshot, disabled: bool = False) -> tuple[set[str], float]:
    current = request(session, bot, api.list_usage()).items
    added = [item for item in current if item.requestId not in calls]
    kinds = {item.operation for item in added}
    report(f"新增用量 {[(item.operation, item.requestId, item.outcome, item.charged) for item in added]}")
    assert required <= kinds
    if "title" in required:
        assert sum(item.operation == "title" for item in added) == 1
    if disabled:
        assert "title" not in kinds
    for item in added:
        assert item.state == "settled" and item.outcome == "completed" and item.billingBasis == "metered"
        assert item.charged > 0
        if item.operation == "transcription":
            assert item.audioSeconds is not None and item.audioSeconds > 0
    after = request(session, bot, api.get_wallet()).available
    total = sum(Decimal(str(x.charged)) for x in added)
    report(f"钱包从 {balance} 到 {after}，明细合计 {total}")
    assert Decimal(str(balance)) - Decimal(str(after)) == total
    # Each scenario starts a new conversation. Voice input is billed before it exists.
    summary = request(session, bot, api.get_conversation_usage(id=conversation.usage_id))
    expected = sum(Decimal(str(item.charged)) for item in added if item.operation in {"chat", "title"})
    report(f"会话 {conversation.usage_id}，累计 {summary.charged}，预期 {expected}，待结算 {summary.pending}")
    assert summary.since and not summary.pending and Decimal(str(summary.charged)) == expected
    report("明细、余额和会话累计消耗一致 " + ", ".join(sorted(kinds)))
    return {x.requestId for x in current}, after


def test_consumer_live(qapp: QApplication, qtbot: QtBot, app_paths: AppPaths, tmp_path: Path,
                       monkeypatch: pytest.MonkeyPatch) -> None:
    from infra.consumer.ops.inbox import tagged_address

    address = tagged_address(os.environ["CONSUMER_IMAP_ADDRESS"])
    catalog = json.loads((Path(__file__).parents[1] / "fixtures/consumer/catalog.json").read_text())
    journey(qtbot, app_paths, tmp_path, monkeypatch, "http://127.0.0.1:8788", "http://127.0.0.1:9000", address, catalog)


def journey(qtbot: QtBot, app_paths: AppPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
            origin: str, gateway: str, address: str, catalog: Catalog | None) -> None:
    attended = catalog is None
    write_saved_locale(app_paths, "zh_CN")
    session = ConsumerSession(origin, gateway_url=gateway)
    services: list[ApplicationServices] = []
    app, window = build_main_window(show_splash=False, consumer_session=session, on_services_ready=services.append)
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    dialog = ConsumerAccountDialog(session, window)
    dialog.show()
    try:
        retry_at = sign_in(dialog, qtbot, address, attended)
        assert session.active is not None, "钱包已加载，但桌面会话未建立"
        assert session.active.account.gatewayAccess and session.active.account.transcription and session.active.account.title
        account = session.active.account.id
        if catalog is None:
            checkout(dialog, qtbot, None, True)
        else:
            assert dialog.wallet is not None
            assert dialog.wallet.buckets.free == catalog["signup"]
        dialog.close()
        qtbot.waitUntil(lambda: bool(services))
        calls = {x.requestId for x in request(session, qtbot, api.list_usage()).items}
        balance = request(session, qtbot, api.get_wallet()).available
        title_setting(window, qtbot, app_paths, True)
        data = tmp_path / "sales.csv"
        data.write_text("地区,订单额\n华北,325\n华南,643\n华北,478\n华南,621\n", encoding="utf-8-sig")
        analysis = analyze(window, services[0].agent.harness, qtbot, "根据附件汇总各地区订单额，只告诉我最高的地区及合计金额，金额用阿拉伯数字表示。", "1264", data)
        # The onboarding conversation has a product-defined title. Only new, untitled threads auto-name.
        calls, balance = metered(session, qtbot, calls, balance, {"chat"}, conversation=analysis, disabled=True)
        find_control(window, "main.history.new-thread", QPushButton).click()
        qtbot.waitUntil(lambda: window.conversation_thread_id is None, timeout=8000)
        analysis = analyze(window, services[0].agent.harness, qtbot,
                "计算年销量。上半年 370 件、下半年 312 件，只回复合计的阿拉伯数字。", "682")
        # A final chat message unlocks the composer before the independent title update.
        thread_id = window.conversation_thread_id
        assert thread_id is not None
        qtbot.waitUntil(lambda: bool(services[0].agent.harness.get_thread_snapshot(thread_id).thread.title),
                        timeout=60_000)
        title = services[0].agent.harness.get_thread_snapshot(thread_id).thread.title
        report(f"新会话标题已保存 {title!r}")
        calls, balance = metered(session, qtbot, calls, balance, {"chat", "title"}, conversation=analysis)
        title_setting(window, qtbot, app_paths, False)
        find_control(window, "main.history.new-thread", QPushButton).click()
        qtbot.waitUntil(lambda: window.conversation_thread_id is None, timeout=8000)
        spoken = voice(session, qtbot)
        analysis = analyze(window, services[0].agent.harness, qtbot, spoken + " 数据为东区 126 元、西区 375 元，只回复销售收入合计的阿拉伯数字。", "501")
        metered(session, qtbot, calls, balance, {"chat", "transcription"}, conversation=analysis, disabled=True)
        report("关闭自动命名后，新会话没有命名消费")
        if catalog is not None:
            wallet = request(session, qtbot, api.get_wallet())
            qtbot.waitUntil(lambda: datetime.now(timezone.utc) >= retry_at, timeout=95_000)
            session.sign_out()
            dialog = ConsumerAccountDialog(session, window)
            dialog.show()
            sign_in(dialog, qtbot, address, False)
            assert session.active is not None and session.active.account.id == account and dialog.wallet == wallet
            report("同一身份重新登录，赠额只发一次")
            checkout(dialog, qtbot, catalog["packs"], False)
    finally:
        if dialog.isVisible():
            dialog.close()
        if session.active:
            session.sign_out()
            qtbot.waitUntil(lambda: not session._pending, timeout=18_000)
        window.close()
        app.processEvents()
