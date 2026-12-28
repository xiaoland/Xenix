from __future__ import annotations

import base64
import json
import time
from array import array
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtNetwork import QHostAddress
from PySide6.QtTest import QTest
from PySide6.QtWebSockets import QWebSocket, QWebSocketServer
from PySide6.QtWidgets import QWidget

from xenix.services.ai_providers import AIProviderConfig
from xenix.services.transcription import TranscriptionSettings, VoiceVocabulary
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.conversation.inputs import ThreadInput
from xenix.ui.conversation.shortcuts import DEFAULT_VOICE_SHORTCUT, ConversationShortcuts
from xenix.ui.conversation_voice import ConversationVoice, VoiceServices
from xenix.ui.settings import voice as voice_settings
from xenix.ui.settings.voice import VoiceSettingsEditor
from xenix.ui.voice.hold_key import HOLD_MS
from xenix.ui.voice.microphones import Microphone, input_device
from xenix.ui.voice.realtime import SpeechStream
from xenix.ui.voice.recorder import MicrophoneRecorder, Resampler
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


class FakeStream(SpeechStream):
    def __init__(self) -> None:
        QObject.__init__(self)
        self.ready = True
        self.sent = b""
        self.finishing = False
        self.aborted = False

    def send(self, pcm: bytes) -> None:
        self.sent += pcm

    def finish(self) -> None:
        self.finishing = True

    def abort(self) -> None:
        self.aborted = True
        self.blockSignals(True)


class FakeTranscriber(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.state = VoiceAvailability.READY
        self.contexts: list[str] = []
        self.streams: list[FakeStream] = []

    def availability(self) -> VoiceAvailability:
        return self.state

    def open(self, context: Callable[[], str]) -> SpeechStream:
        self.contexts.append(context())
        self.streams.append(FakeStream())
        return self.streams[-1]

    def explain(self, code: str) -> str:
        return code

    @property
    def stream(self) -> FakeStream:
        return self.streams[-1]

    def hear(self, confirmed: str, tentative: str = "") -> None:
        self.stream.heard.emit(confirmed, tentative)

    def succeed(self, text: str) -> None:
        self.stream.finished.emit(text)

    def fail(self, code: str) -> None:
        self.stream.failed.emit(code)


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
    assert harness.transcriber.stream.aborted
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
    harness.transcriber.stream.ready = False
    harness.transcriber.fail("offline")
    assert harness.composer.voice_bar.message == "offline"
    assert not harness.recorder.running
    harness.composer.voice_bar.primary_button.click()
    assert harness.state is VoiceState.TRANSCRIBING
    assert harness.transcriber.stream.sent == SPEECH
    harness.transcriber.succeed("again")
    assert harness.text == "again"


def test_words_appear_while_speaking(harness: Harness) -> None:
    editor = harness.composer.editor
    editor.setPlainText("请按旧的汇总")
    cursor = editor.textCursor()
    cursor.setPosition(2)
    cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    harness.start()
    harness.recorder.captured.emit(b"live")
    assert harness.transcriber.stream.sent == b"live"
    harness.transcriber.hear("", "地区河")
    assert harness.text == "请按地区河汇总"
    harness.transcriber.hear("地区", "和月份")
    assert harness.text == "请按地区和月份汇总"
    QTest.keyClicks(editor, "x")
    assert harness.text == "请按地区和月份汇总"
    colors = {}
    for position in (4, 7):
        cursor.setPosition(position)
        colors[position] = cursor.charFormat().foreground().color().name()
    assert colors[4] != colors[7]

    harness.voice.toggle()
    harness.transcriber.succeed("地区和月份")
    assert harness.text == "请按地区和月份汇总"
    cursor.setPosition(7)
    assert cursor.charFormat().foreground().color().name() == colors[4]
    assert not editor.isReadOnly()
    editor.undo()
    assert harness.text == "请按旧的汇总"


def test_escape_restores_the_draft_after_live_words(harness: Harness) -> None:
    harness.composer.editor.setPlainText("📊draft")
    harness.composer.editor.selectAll()
    harness.start()
    harness.transcriber.hear("heard", " more")
    assert harness.text == "heard more"
    QTest.keyClick(harness.composer.editor, Qt.Key.Key_Escape)
    assert harness.text == "📊draft"
    assert not harness.composer.editor.isReadOnly()


def test_lost_connection_does_not_interrupt_the_speaker(harness: Harness) -> None:
    harness.start()
    harness.transcriber.hear("先看", "销售")
    harness.transcriber.fail("interrupted")
    assert harness.state is VoiceState.RECORDING
    assert harness.text == "先看销售"
    harness.voice.toggle()
    assert harness.state is VoiceState.TRANSCRIBING
    assert len(harness.transcriber.streams) == 2
    assert harness.transcriber.stream.sent == SPEECH
    harness.transcriber.hear("先")
    assert harness.text == "先看销售"
    harness.transcriber.succeed("先看销售额")
    assert harness.text == "先看销售额"


def test_metered_speech_does_not_silently_resend_audio(harness: Harness) -> None:
    harness.start()
    harness.transcriber.stream.allow_automatic_replay = False
    harness.voice.toggle()
    harness.transcriber.fail("interrupted")
    assert harness.state is VoiceState.FAILED
    assert len(harness.transcriber.streams) == 1


def test_connection_lost_while_finishing_is_replayed_once(harness: Harness) -> None:
    harness.start()
    harness.voice.toggle()
    harness.transcriber.fail("interrupted")
    assert harness.state is VoiceState.TRANSCRIBING
    harness.transcriber.fail("interrupted")
    assert harness.state is VoiceState.FAILED
    assert len(harness.transcriber.streams) == 2


def test_signing_out_stops_listening(harness: Harness) -> None:
    harness.start()
    harness.transcriber.state = VoiceAvailability.HIDDEN
    harness.transcriber.changed.emit()
    assert harness.state is VoiceState.FAILED
    assert not harness.recorder.running
    assert harness.transcriber.stream.aborted


def test_silence_costs_nothing_and_typing_dismisses_it(harness: Harness) -> None:
    harness.recorder.pcm = bytes([1, 0]) * 16_000
    harness.start()
    harness.voice.toggle()
    assert harness.state is VoiceState.FAILED
    assert harness.transcriber.stream.aborted
    assert harness.composer.voice_bar.message.startswith("Nothing was heard")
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
    spoken_in, other = harness.lane, ThreadInput()
    harness.composer.editor.setPlainText("first")
    harness.composer.editor.moveCursor(QTextCursor.MoveOperation.End)
    harness.start()
    harness.transcriber.hear("sec")

    def switch(lane: ThreadInput) -> None:
        harness.lane.draft_text = harness.text
        harness.lane = lane
        harness.composer.restore_draft(lane.draft_text, ())
        harness.voice.lane_changed()

    switch(other)
    assert not harness.composer.editor.isReadOnly()
    assert harness.state is VoiceState.TRANSCRIBING
    assert not harness.composer.voice_bar.isVisible()
    assert not harness.composer.voice_button.isEnabled()
    harness.transcriber.succeed("second")
    assert spoken_in.draft_text == "first second"
    assert harness.text == ""
    assert harness.composer.voice_button.isEnabled()

    switch(spoken_in)
    harness.start()
    harness.transcriber.hear("thi")
    switch(other)
    switch(spoken_in)
    harness.transcriber.succeed("third")
    assert harness.text == "first second third"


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


def test_hold_also_finishes_when_the_modifier_is_released_first(harness: Harness, qtbot: Any) -> None:
    # macOS sends no key-up for the letter while ⌘ is held; releasing ⌘ itself must end the hold.
    combination = ConversationShortcuts().voice
    meta = combination.startswith("Meta")
    modifier = Qt.KeyboardModifier.MetaModifier if meta else Qt.KeyboardModifier.ControlModifier
    editor = harness.composer.editor
    QTest.keyPress(editor, Qt.Key.Key_M, modifier)
    harness.wait_started()
    qtbot.wait(HOLD_MS + 60)
    QTest.keyRelease(editor, Qt.Key.Key_Meta if meta else Qt.Key.Key_Control)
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
    assert (loaded.send, loaded.alternate) == (payload["send"], payload["steer"])
    assert loaded.working_send == "queue"


class SpeechServer(QObject):
    """Speak the service's side of the protocol on a loopback socket."""

    def __init__(self, *, create: bool = True) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []
        self.requests: list[tuple[str, bytes]] = []
        self.answer: list[dict[str, Any]] = []
        self._create = create
        self._server = QWebSocketServer("speech", QWebSocketServer.SslMode.NonSecureMode, self)
        assert self._server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost))
        self._server.newConnection.connect(self._connected)
        self.url = f"http://127.0.0.1:{self._server.serverPort()}/v1"

    def _connected(self) -> None:
        client = self._server.nextPendingConnection()
        self.client: QWebSocket = client
        request = client.request()
        self.requests.append((
            request.url().path() + "?" + request.url().query(), bytes(request.rawHeader("Authorization").data()),
        ))
        client.textMessageReceived.connect(self._received)
        if self._create:
            self.reply({"type": "session.created"})

    def reply(self, event: dict[str, Any]) -> None:
        self.client.sendTextMessage(json.dumps(event))

    def _received(self, message: str) -> None:
        event = json.loads(message)
        self.events.append(event)
        if event["type"] == "session.update":
            self.reply({"type": "session.updated"})
        elif event["type"] == "input_audio_buffer.commit":
            self.reply(self.answer.pop(0))
        elif event["type"] == "session.finish":
            for answer in self.answer:
                self.reply(answer)

    @property
    def audio(self) -> bytes:
        return b"".join(base64.b64decode(event["audio"]) for event in self.events if "audio" in event)

    @property
    def types(self) -> list[str]:
        return [event["type"] for event in self.events if "audio" not in event]


def _provider(url: str) -> ProviderTranscriber:
    return ProviderTranscriber(lambda: TranscriptionSettings(base_url=url, api_key="key", model="asr-realtime"))


def _text(item: str, text: str, stash: str) -> dict[str, Any]:
    return {
        "type": "conversation.item.input_audio_transcription.text", "item_id": item, "text": text, "stash": stash,
    }


def _completed(item: str, transcript: str) -> dict[str, Any]:
    return {
        "type": "conversation.item.input_audio_transcription.completed", "item_id": item, "transcript": transcript,
    }


def test_live_stream_over_a_socket(qtbot: Any) -> None:
    server = SpeechServer()
    server.answer = [_completed("2", "再看复购率。"), {"type": "session.finished"}]
    transcriber = _provider(server.url)
    stream = transcriber.open(lambda: "Xenix")
    heard: list[tuple[str, str]] = []
    texts: list[str] = []
    failures: list[str] = []
    stream.heard.connect(lambda *parts: heard.append(parts))
    stream.finished.connect(texts.append)
    stream.failed.connect(failures.append)
    # Speech starts before the connection does.
    stream.send(SPEECH[:10_000])
    qtbot.waitUntil(lambda: len(server.audio) == 9_600)
    server.reply(_completed("1", "先看销售额。"))
    server.reply(_text("2", "再看", "复购。"))
    qtbot.waitUntil(lambda: bool(heard) and heard[-1] == ("先看销售额。再看", "复购"))
    shown = [confirmed + tentative for confirmed, tentative in heard]
    assert shown == ["先看销售额。再看复购"[:length] for length in range(1, 11)]
    stream.send(SPEECH[10_000:])
    stream.finish()
    qtbot.waitUntil(lambda: bool(texts))

    assert texts == ["先看销售额。再看复购率。"]
    assert failures == []
    assert server.audio == SPEECH
    assert server.requests == [("/v1/realtime?model=asr-realtime", b"Bearer key")]
    assert server.types == ["session.update", "session.finish"]
    session = server.events[0]["session"]
    assert session["input_audio_transcription"] == {"corpus": {"text": "Xenix"}}
    assert session["turn_detection"]["type"] == "server_vad"


def test_finished_recording_is_sent_in_committed_segments(qtbot: Any) -> None:
    server = SpeechServer()
    server.answer = [_completed("1", "你好"), {"type": "session.finished"}]
    transcriber = _provider(server.url)
    stream = transcriber.open(str)
    texts: list[str] = []
    stream.finished.connect(texts.append)
    stream.send(SPEECH)
    stream.finish()
    qtbot.waitUntil(lambda: bool(texts))
    assert server.audio == SPEECH
    assert server.types == ["session.update", "input_audio_buffer.commit", "session.finish"]
    assert server.events[0]["session"]["turn_detection"] is None


def test_settings_warn_about_a_model_without_live_transcription(qtbot: Any, tmp_path: Path) -> None:
    live, silent = SpeechServer(), SpeechServer(create=False)
    editor = VoiceSettingsEditor(tmp_path / "voice.json", tmp_path / "microphone.json", choose_model=True)
    qtbot.addWidget(editor)
    editor.set_providers([
        AIProviderConfig(key="live", base_url=live.url, models=[], transcription_models=["asr-realtime"]),
        AIProviderConfig(key="silent", base_url=silent.url, models=[], transcription_models=["asr-file"]),
        AIProviderConfig(key="gone", base_url="http://127.0.0.1:1/v1", models=[], transcription_models=["asr-gone"]),
    ])
    hint, selector = editor._model_hint, editor._model_selector

    def choose(key: str) -> None:
        selector.setCurrentIndex(selector.findData(key))
        selector.activated.emit(selector.currentIndex())

    assert not live.requests
    editor.show()
    qtbot.waitUntil(lambda: live.types == ["session.update"] and editor._check is None)
    assert hint.isHidden()

    choose("silent/asr-file")
    qtbot.waitUntil(lambda: bool(silent.requests))
    assert hint.isHidden()
    silent.client.close()
    qtbot.waitUntil(hint.isVisible)
    assert "as you speak with asr-file" in hint.text()

    # The answer is kept while the page is closed and reopened.
    editor.hide()
    editor.show()
    assert hint.isVisible() and editor._check is None

    # An unreachable service says nothing about the model.
    choose("gone/asr-gone")
    assert hint.isHidden()
    qtbot.waitUntil(lambda: editor._check is None)
    assert hint.isHidden()
    assert not live.audio


def test_stream_failures(qtbot: Any) -> None:
    server = SpeechServer()
    transcriber = _provider(server.url)
    failures: list[str] = []

    def opened(source: ProviderTranscriber = transcriber) -> SpeechStream:
        stream = source.open(str)
        stream.failed.connect(failures.append)
        return stream

    stream = opened()
    qtbot.waitUntil(lambda: stream.ready)
    server.reply({"type": "error", "error": {"code": "model_not_found"}})
    qtbot.waitUntil(lambda: len(failures) == 1)
    stream = opened()
    qtbot.waitUntil(lambda: stream.ready)
    server.client.close()
    qtbot.waitUntil(lambda: len(failures) == 2)
    unreachable = _provider("http://127.0.0.1:1/v1")
    opened(unreachable)
    qtbot.waitUntil(lambda: len(failures) == 3)
    assert failures == ["model_not_found", "interrupted", "offline"]
    opened().abort()
    qtbot.wait(100)
    assert len(failures) == 3

    refusing = SpeechServer(create=False)
    refused = _provider(refusing.url)
    opened(refused)
    qtbot.waitUntil(lambda: bool(refusing.requests))
    refusing.reply({"code": "InvalidParameter", "message": "Model not exist."})
    qtbot.waitUntil(lambda: len(failures) == 4)
    opened(refused)
    qtbot.waitUntil(lambda: len(refusing.requests) == 2)
    refusing.client.close()
    qtbot.waitUntil(lambda: len(failures) == 5)
    assert failures[3:] == ["InvalidParameter", "unavailable"]


@pytest.mark.parametrize("rate", [48_000, 44_100, 16_000, 8_000])
def test_resampling_in_pieces_matches_the_whole(rate: int) -> None:
    from scipy.signal import resample_poly

    samples = (0.5 * np.sin(2 * np.pi * 440 * np.arange(rate) / rate)).astype(np.float32)
    resampler = Resampler(rate)
    pieces = [resampler.feed(piece) for piece in np.array_split(samples, 37)]
    heard = np.frombuffer(b"".join(pieces) + resampler.flush(), dtype="<i2")[:16_000]
    assert heard.size == 16_000
    whole = resample_poly(samples, 16_000, rate) * 32_767
    assert np.abs(heard - whole).max() <= 2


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
