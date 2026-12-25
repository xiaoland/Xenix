"""Getting Started: a first launch opens a bare composer holding an example request that starts a guided thread."""

from __future__ import annotations

from unittest.mock import Mock

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QPlainTextEdit, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from tests.support.ui_queries import find_control
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.consumer_account import require_chat
from xenix.ui.conversation.draft_welcome import DraftWelcome
from xenix.ui.conversation.presentation import ComposerAttachmentStatus

from .main_window_fixture import _snapshot, _window


def _created(harness, thread_id: int = 103):
    snapshot = _snapshot(thread_id, "Getting started")
    harness.snapshots[thread_id] = snapshot
    harness.create_thread = Mock(return_value=snapshot)
    return harness.create_thread


def test_first_conversation_keeps_the_welcome_and_prefills_an_example_request(qtbot: QtBot, ui_artifacts, tmp_path):
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path, empty=True)
    welcome = find_control(window, "chat.draft.welcome", DraftWelcome)
    editor = find_control(window, "chat.composer.editor", QPlainTextEdit)
    assert welcome.isVisible() and find_control(window, "chat.draft.starters", QWidget).isVisible()
    assert editor.toPlainText() in welcome.onboarding_questions()
    create = _created(harness)

    find_control(window, "chat.composer.send-or-stop", QPushButton).click()

    create.assert_called_once_with(interface_locale="en_US", project_id=None, onboarding=True)
    assert executor.submissions[-1].submission.text in welcome.onboarding_questions()


def test_later_new_analyses_are_plain_drafts_with_the_welcome(qtbot: QtBot, ui_artifacts, tmp_path):
    window, harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    editor = find_control(window, "chat.composer.editor", QPlainTextEdit)
    welcome = find_control(window, "chat.draft.welcome", DraftWelcome)
    find_control(window, "main.history.new-thread", QPushButton).click()
    assert welcome.isVisible() and find_control(window, "chat.draft.starters", QWidget).isVisible()
    assert not editor.toPlainText()
    create = _created(harness)
    editor.setPlainText("Summarize my sales")
    window._thread_detail_view.message_submitted.emit("Summarize my sales", [], "")
    create.assert_called_once_with(interface_locale="en_US", project_id=None, onboarding=False)


def test_example_requests_rotate_and_never_replace_what_the_user_typed(qtbot: QtBot):
    view = ThreadDetailView()
    qtbot.addWidget(view)
    editor = view.composer.editor
    seen = []
    for _ in range(12):
        view.set_draft_view(True, onboarding=True)
        seen.append(editor.toPlainText())
    assert all(a != b for a, b in zip(seen, seen[1:], strict=False)) and len(set(seen)) >= 3
    view.set_draft_view(True, onboarding=True, question=2)
    view.retranslate_ui()
    assert editor.toPlainText() == view.welcome.onboarding_questions()[2]
    view.set_draft_view(True, onboarding=False)
    assert not editor.toPlainText()
    view.set_draft_view(True, onboarding=True)
    qtbot.keyClicks(editor, "x")
    assert editor.toPlainText() == "x"
    view.set_draft_view(True, onboarding=True)
    view.set_draft_view(True, onboarding=False)
    assert editor.toPlainText() == "x"


def test_choosing_a_starter_stops_the_examples_and_keeps_its_request(qtbot: QtBot):
    view = ThreadDetailView()
    qtbot.addWidget(view)
    view.set_draft_view(True, onboarding=True)
    assert view.starters.isVisibleTo(view) and view._examples.active
    view.starters._buttons[1].click()
    assert not view._examples.active and view.composer.editor.toPlainText() == view.starters._prompts()[1]
    view._examples.rotate()
    assert view.composer.editor.toPlainText() == view.starters._prompts()[1]


def test_input_method_text_replaces_the_example(qtbot: QtBot):
    view = ThreadDetailView()
    qtbot.addWidget(view)
    view.set_draft_view(True, onboarding=True)
    commit = QInputMethodEvent()
    commit.setCommitString("你好")
    QApplication.sendEvent(view.composer.editor, commit)
    assert view.composer.editor.toPlainText() == "你好"


def test_rotation_types_the_next_example_and_send_mid_animation_sends_the_whole_sentence(qtbot: QtBot):
    view = ThreadDetailView()
    qtbot.addWidget(view)
    view.show()
    editor = view.composer.editor
    questions = view.welcome.onboarding_questions()
    view.set_draft_view(True, onboarding=True, question=0)
    view._examples.rotate()
    assert view._examples.animating
    qtbot.waitUntil(lambda: editor.toPlainText() == questions[1] and not view._examples.animating, timeout=8000)
    view._examples.rotate()
    qtbot.waitUntil(lambda: editor.toPlainText() != questions[1] and view._examples.animating)
    with qtbot.waitSignal(view.message_submitted) as sent:
        qtbot.mouseClick(view.composer.findChild(QPushButton, "sendButton"), Qt.MouseButton.LeftButton)
    assert sent.args[0] == questions[2] and not view._examples.active


def test_answer_reply_sends_a_complete_message_and_keeps_the_draft(qtbot: QtBot):
    view = ThreadDetailView()
    qtbot.addWidget(view)
    view.composer.editor.setPlainText("unsent draft")
    with qtbot.waitSignal(view.message_submitted) as sent:
        view.timeline.reply_requested.emit("Make it a combo and show the margin.", False)
    assert sent.args[:2] == ["Make it a combo and show the margin.", []]
    assert view.composer.editor.toPlainText() == "unsent draft"


def test_attach_reply_sends_its_message_with_the_picked_files_once_they_are_ready(qtbot: QtBot, tmp_path, monkeypatch):
    view = ThreadDetailView()
    qtbot.addWidget(view)
    orders = tmp_path / "orders.csv"
    orders.write_text("dish,qty\n", encoding="utf-8")
    picked: list[list[str]] = [[], [str(orders)]]
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args, **kwargs: (picked.pop(0), ""))
    sent = Mock()
    view.message_submitted.connect(sent)

    view.timeline.reply_requested.emit("Redo this with my orders.", True)
    assert not sent.called and view.composer.editor.toPlainText() == ""

    with qtbot.waitSignal(view.files_attached) as attached:
        view.timeline.reply_requested.emit("Redo this with my orders.", True)
    assert not sent.called
    view.set_attachment_status(attached.args[0][0], ComposerAttachmentStatus.READY)
    sent.assert_called_once()
    assert sent.call_args.args[:2] == ("Redo this with my orders.", [str(orders.resolve())])


class _Session(QObject):
    changed = Signal()

    def __init__(self, active=None) -> None:
        super().__init__()
        self.active = active


def _account(chat: bool):
    return Mock(account=Mock(chat=chat))


class _Dialog:
    def __init__(self, session: _Session, then) -> None:
        self.session, self.then, self.accepted = session, then, False

    def exec(self) -> None:
        self.then(self.session)

    def accept(self) -> None:
        self.accepted = True

    def deleteLater(self) -> None:
        pass


def _gate(session: _Session, then) -> tuple[bool, list[_Dialog]]:
    dialogs: list[_Dialog] = []

    def factory(s, _owner):
        dialogs.append(_Dialog(s, then))
        return dialogs[-1]

    return require_chat(session, Mock(), dialog_factory=factory), dialogs


def _sign_in(session: _Session) -> None:
    session.active = _account(True)
    session.changed.emit()


def test_signing_in_from_the_gate_closes_the_dialog_and_admits_the_message():
    admitted, dialogs = _gate(_Session(), _sign_in)
    assert admitted and dialogs[0].accepted


def test_closing_the_gate_without_signing_in_holds_the_message():
    admitted, dialogs = _gate(_Session(), lambda _session: None)
    assert not admitted and not dialogs[0].accepted


def test_a_chat_enabled_account_skips_the_gate():
    admitted, dialogs = _gate(_Session(_account(True)), _sign_in)
    assert admitted and dialogs == []


def test_a_signed_in_account_without_chat_keeps_the_dialog_open_until_closed():
    def update(session):
        session.active = _account(False)
        session.changed.emit()

    admitted, dialogs = _gate(_Session(_account(False)), update)
    assert not admitted and not dialogs[0].accepted
