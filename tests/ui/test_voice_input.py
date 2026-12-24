from __future__ import annotations

import json
import threading
import time
from array import array
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from xenix.consumer_transcription import transcription_operation
from xenix.services.transcription import TranscriptionSettings, VoiceVocabulary, wav_from_pcm
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.conversation.inputs import ThreadInput
from xenix.ui.conversation.shortcuts import DEFAULT_VOICE_SHORTCUT, ConversationShortcuts
from xenix.ui.conversation_voice import ConversationVoice, VoiceServices
from xenix.ui.settings import voice as voice_settings
from xenix.ui.settings.voice import VoiceSettingsEditor
from xenix.ui.voice.hold_key import HOLD_MS
from xenix.ui.voice.microphones import Microphone, input_device
from xenix.ui.voice.recorder import MicrophoneRecorder
from xenix.ui.voice.session import VoiceState
from xenix.ui.voice.transcribers import ProviderTranscriber, VoiceAvailability

SPEECH = array("h", [2_000, -2_000] * 8_000).tobytes()


class FakeRecorder(MicrophoneRecorder):
    def __init__(self) -> None:
        super().__init__()
        self.available = True
        self.pcm = SPEECH
        self.elapsed = 1.0
        self.running = False

    @property
    def seconds(self) -> float:
        return self.elapsed

    def start(self) -> bool:
        self.running = self.available
        return self.available

    def stop(self) -> bytes:
        running, self.running = self.running, False
        return self.pcm if running else b""


class FakeTranscriber(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.state = VoiceAvailability.READY
        self.contexts: list[str] = []
        self.cancelled = 0
        self.succeed: Callable[[str], None] = lambda _text: None
        self.fail: Callable[[str], None] = lambda _message: None

    def availability(self) -> VoiceAvailability:
        return self.state

    def transcribe(
        self, wav: bytes, context: str, success: Callable[[str], None], failure: Callable[[str], None],
    ) -> Callable[[], None]:
        self.contexts.append(context)
        self.succeed, self.fail = success, failure

        def cancel() -> None:
            self.cancelled += 1

        return cancel


class Harness:
    def __init__(self, qtbot: Any, tmp_path: Path) -> None:
        self._qtbot = qtbot
        self.window = QWidget()
        qtbot.addWidget(self.window)
        self.view = ThreadDetailView(parent=self.window)
        self.window.resize(900, 640)
        self.view.resize(900, 640)
        self.lane = ThreadInput()
        self.transcriber = FakeTranscriber()
        self.recorder = FakeRecorder()
        self.vocabulary = tmp_path / "voice.json"
        self.hints: list[str] = ["订单金额"]
        self.voice = ConversationVoice(
            VoiceServices(
                self.transcriber, self.vocabulary, tmp_path / "microphone.json", lambda _thread, _project: self.hints,
            ),
            self.view, lambda: self.lane, self.window, recorder=self.recorder,
        )
        self.voice.set_shortcut(DEFAULT_VOICE_SHORTCUT)
        self.window.show()
        qtbot.waitExposed(self.window)
        self.window.activateWindow()
        self.composer.editor.setFocus()
        self.sent: list[str] = []
        self.view.message_submitted.connect(lambda text, *_rest: self.sent.append(text))

    def start(self) -> None:
        self.voice.toggle()
        self.wait_started()

    def wait_started(self) -> None:
        assert self.state is VoiceState.STARTING
        self._qtbot.waitUntil(lambda: self.state is not VoiceState.STARTING)

    @property
    def composer(self) -> Any:
        return self.view.composer

    @property
    def state(self) -> VoiceState:
        return self.voice.session.state

    @property
    def text(self) -> str:
        return self.composer.editor.toPlainText()


@pytest.fixture
def harness(qtbot: Any, tmp_path: Path) -> Iterator[Harness]:
    instance = Harness(qtbot, tmp_path)
    yield instance
    instance.voice.shutdown()


def test_click_speak_and_insert_without_sending(harness: Harness) -> None:
    VoiceVocabulary(terms=["XGBoost"]).save(harness.vocabulary)
    harness.composer.editor.setPlainText("请用训练")
    cursor = harness.composer.editor.textCursor()
    cursor.setPosition(2)
    harness.composer.editor.setTextCursor(cursor)

    harness.composer.voice_button.click()
    harness.wait_started()
    assert harness.state is VoiceState.RECORDING
    assert harness.composer.voice_bar.isVisible()
    assert not harness.composer.send_button.isVisible()
    harness.composer.voice_bar.primary_button.click()
    assert harness.state is VoiceState.TRANSCRIBING
    harness.transcriber.succeed(" xg boost ")

    assert harness.text == "请用XGBoost训练"
    assert harness.transcriber.contexts == ["XGBoost\n订单金额"]
    assert harness.sent == []
    assert harness.composer.send_button.isVisible()
    harness.composer.editor.undo()
    assert harness.text == "请用训练"


def test_enter_finishes_and_escape_discards(harness: Harness) -> None:
    harness.composer.editor.setPlainText("draft")
    harness.start()
    QTest.keyClick(harness.composer.editor, Qt.Key.Key_Return)
    assert harness.state is VoiceState.TRANSCRIBING
    assert harness.sent == []
    QTest.keyClick(harness.composer.editor, Qt.Key.Key_Escape)
    assert harness.state is VoiceState.IDLE
    assert harness.transcriber.cancelled == 1
    harness.transcriber.succeed("late")
    assert harness.text == "draft"
    QTest.keyClick(harness.composer.editor, Qt.Key.Key_Return)
    assert harness.sent == ["draft"]


def test_latin_words_get_a_space_and_chinese_does_not(harness: Harness) -> None:
    for spoken in ("show sales", "by region", "按月"):
        harness.start()
        harness.voice.toggle()
        harness.transcriber.succeed(spoken)
    assert harness.text == "show sales by region按月"


@pytest.mark.parametrize(("draft", "start", "end"), [
    ("📊show replace sales", 7, 14),
    ("📊show|sales", 6, 7),
])
def test_voice_inserts_between_latin_words_after_an_emoji(harness: Harness, draft: str, start: int, end: int) -> None:
    editor = harness.composer.editor
    editor.setPlainText(draft)
    cursor = editor.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    harness.start()
    harness.voice.toggle()
    harness.transcriber.succeed("monthly")
    assert harness.text == "📊show monthly sales"
    assert harness.sent == []
    editor.undo()
    assert harness.text == draft


def test_failure_keeps_the_recording_for_retry(harness: Harness) -> None:
    harness.start()
    harness.voice.toggle()
    harness.transcriber.fail("offline")
    assert harness.composer.voice_bar.message == "offline"
    harness.composer.voice_bar.primary_button.click()
    assert harness.state is VoiceState.TRANSCRIBING
    harness.transcriber.succeed("again")
    assert harness.text == "again"


def test_silence_costs_nothing_and_typing_dismisses_it(harness: Harness) -> None:
    harness.recorder.pcm = bytes([1, 0]) * 16_000
    harness.start()
    harness.voice.toggle()
    assert harness.state is VoiceState.FAILED
    assert harness.transcriber.contexts == []
    QTest.keyClicks(harness.composer.editor, "a")
    assert harness.state is VoiceState.IDLE
    assert harness.composer.send_button.isVisible()


def test_missing_microphone_can_try_again(harness: Harness) -> None:
    harness.recorder.available = False
    harness.start()
    assert harness.state is VoiceState.FAILED
    harness.recorder.available = True
    harness.composer.voice_bar.primary_button.click()
    harness.wait_started()
    assert harness.state is VoiceState.RECORDING


def test_time_limit_finishes_instead_of_losing_speech(harness: Harness) -> None:
    harness.start()
    harness.recorder.elapsed = 180.0
    harness.recorder.level_changed.emit(0.1)
    assert harness.state is VoiceState.TRANSCRIBING


def test_text_returns_to_the_conversation_it_was_spoken_in(harness: Harness) -> None:
    spoken_in = harness.lane
    harness.start()
    spoken_in.draft_text = "first"
    harness.lane = ThreadInput()
    harness.voice.lane_changed()
    assert harness.state is VoiceState.TRANSCRIBING
    assert not harness.composer.voice_bar.isVisible()
    assert not harness.composer.voice_button.isEnabled()
    harness.transcriber.succeed("second")
    assert spoken_in.draft_text == "first second"
    assert harness.text == ""
    assert harness.composer.voice_button.isEnabled()


def test_deleting_the_conversation_discards_its_recording(harness: Harness) -> None:
    harness.start()
    harness.voice.forget(ThreadInput())
    assert harness.state is VoiceState.RECORDING
    harness.voice.forget(harness.lane)
    assert harness.state is VoiceState.IDLE


def test_shortcut_tap_locks_and_hold_finishes_on_release(harness: Harness, qtbot: Any) -> None:
    combination = ConversationShortcuts().voice
    modifier = Qt.KeyboardModifier.MetaModifier if combination.startswith("Meta") else Qt.KeyboardModifier.ControlModifier
    editor = harness.composer.editor
    QTest.keyClick(editor, Qt.Key.Key_M, modifier)
    harness.wait_started()
    assert harness.state is VoiceState.RECORDING
    QTest.keyClick(editor, Qt.Key.Key_M, modifier)
    assert harness.state is VoiceState.TRANSCRIBING
    harness.transcriber.succeed("tap")

    QTest.keyPress(editor, Qt.Key.Key_M, modifier)
    harness.wait_started()
    qtbot.wait(HOLD_MS + 60)
    assert harness.state is VoiceState.RECORDING
    QTest.keyRelease(editor, Qt.Key.Key_M, modifier)
    assert harness.state is VoiceState.TRANSCRIBING


def test_tap_stays_a_tap_while_a_cold_microphone_blocks(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    start = harness.recorder.start

    def slow_start() -> bool:
        time.sleep((HOLD_MS + 60) / 1000)
        return start()

    monkeypatch.setattr(harness.recorder, "start", slow_start)
    combination = ConversationShortcuts().voice
    modifier = Qt.KeyboardModifier.MetaModifier if combination.startswith("Meta") else Qt.KeyboardModifier.ControlModifier
    QTest.keyPress(harness.composer.editor, Qt.Key.Key_M, modifier)
    harness.wait_started()
    QTest.keyRelease(harness.composer.editor, Qt.Key.Key_M, modifier)
    assert harness.state is VoiceState.RECORDING


def test_setup_and_hidden_states(harness: Harness) -> None:
    requested: list[bool] = []
    harness.voice.setup_requested.connect(lambda: requested.append(True))
    harness.transcriber.state = VoiceAvailability.NEEDS_SETUP
    harness.voice.toggle()
    assert requested and harness.state is VoiceState.IDLE
    harness.transcriber.state = VoiceAvailability.HIDDEN
    harness.transcriber.changed.emit()
    assert not harness.composer.voice_button.isVisible()
    harness.voice.toggle()
    assert harness.state is VoiceState.IDLE


def test_selected_word_joins_the_vocabulary(harness: Harness) -> None:
    harness.composer.editor.setPlainText("看复购率")
    harness.composer.editor.moveCursor(QTextCursor.MoveOperation.End)
    harness.composer.vocabulary_term_added.emit("复购率")
    assert VoiceVocabulary.load(harness.vocabulary).terms == ["复购率"]


def test_settings_keep_words_added_while_editing(qtbot: Any, tmp_path: Path) -> None:
    path = tmp_path / "voice.json"
    VoiceVocabulary(terms=["one", "two"]).save(path)
    editor = VoiceSettingsEditor(path, tmp_path / "microphone.json", choose_model=True)
    qtbot.addWidget(editor)
    editor.terms_editor.setPlainText("two\nthree")
    VoiceVocabulary.load(path).with_term("added").save(path)
    editor.save_vocabulary()
    assert VoiceVocabulary.load(path).terms == ["added", "two", "three"]


@pytest.mark.parametrize("payload", [
    {"send": "Return", "steer": "Ctrl+Return"},
    {"send": "Return", "steer": DEFAULT_VOICE_SHORTCUT},
])
def test_older_shortcut_files_keep_their_keys(tmp_path: Path, payload: dict[str, str]) -> None:
    path = tmp_path / "shortcuts.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = ConversationShortcuts.load(path)
    assert (loaded.send, loaded.steer) == (payload["send"], payload["steer"])


def test_provider_request_over_http(qtbot: Any) -> None:
    received: list[tuple[str, str | None, dict[str, Any]]] = []
    statuses = [200, 401]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, self.headers["Authorization"], body))
            answer = json.dumps({"choices": [{"message": {"content": "你好 Xenix"}}]}).encode()
            self.send_response(statuses.pop(0))
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        transcriber = ProviderTranscriber(lambda: TranscriptionSettings(
            base_url=f"http://127.0.0.1:{server.server_port}/v1", api_key="key", model="qwen3-asr-flash",
        ))
        texts: list[str] = []
        errors: list[str] = []
        transcriber.transcribe(wav_from_pcm(SPEECH), "Xenix", texts.append, errors.append)
        qtbot.waitUntil(lambda: bool(texts))
        transcriber.transcribe(wav_from_pcm(SPEECH), "", texts.append, errors.append)
        qtbot.waitUntil(lambda: bool(errors))
    finally:
        server.shutdown()
        server.server_close()
    path, authorization, body = received[0]
    assert (path, authorization, body["model"]) == ("/v1/chat/completions", "Bearer key", "qwen3-asr-flash")
    assert texts == ["你好 Xenix"]
    assert "API key" in errors[0]


def test_hosted_request_uses_the_gateway_contract() -> None:
    operation = transcription_operation(wav_from_pcm(SPEECH), "Xenix")
    assert (operation.method, operation.path) == ("POST", "/v1/chat/completions")
    body = json.loads(operation.body or b"")
    assert body["model"] == "transcription"
    assert [message["role"] for message in body["messages"]] == ["system", "user"]


def test_restored_draft_continues_at_its_end(harness: Harness) -> None:
    harness.composer.restore_draft("先看销售额，", ())
    harness.start()
    harness.voice.toggle()
    harness.transcriber.succeed("再看复购率")
    assert harness.text == "先看销售额，再看复购率"


class _Device:
    def __init__(self, identity: str) -> None:
        self._identity = identity

    def id(self) -> QByteArray:
        return QByteArray(self._identity.encode())

    def description(self) -> str:
        return self._identity.title()


def test_recording_uses_the_chosen_microphone_while_it_is_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    built_in, headset = _Device("built-in"), _Device("headset")
    connected = [built_in, headset]
    monkeypatch.setattr(QMediaDevices, "audioInputs", lambda: connected)
    monkeypatch.setattr(QMediaDevices, "defaultAudioInput", lambda: built_in)
    assert input_device(Microphone()) is built_in
    assert input_device(Microphone("headset", "Headset")) is headset
    connected.remove(headset)
    assert input_device(Microphone("headset", "Headset")) is built_in


def test_microphone_choice_survives_unplugging(
    qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    built_in, headset = Microphone("built-in", "Built-in"), Microphone("headset", "Headset")
    connected = [built_in, headset]
    notify: list[Callable[[], None]] = []
    monkeypatch.setattr(voice_settings, "connected_microphones", lambda: (built_in, list(connected)))
    monkeypatch.setattr(voice_settings, "watch_microphones", lambda _parent, changed: notify.append(changed))
    path = tmp_path / "microphone.json"
    editor = VoiceSettingsEditor(tmp_path / "voice.json", path, choose_model=False)
    qtbot.addWidget(editor)
    editor.show()
    selector = editor.microphone_selector
    assert [selector.itemText(row) for row in range(selector.count())] == [
        "System default (Built-in)", "Built-in", "Headset",
    ]
    assert not editor.device_settings_changed
    selector.setCurrentIndex(2)
    assert editor.device_settings_changed
    editor.save_device_settings()
    assert Microphone.load(path) == headset
    assert not editor.device_settings_changed

    connected.remove(headset)
    notify[0]()
    assert selector.currentText() == "Headset (not connected)"
    assert not editor.device_settings_changed
    connected.append(headset)
    notify[0]()
    assert selector.currentText() == "Headset"
    assert len(notify) == 1
