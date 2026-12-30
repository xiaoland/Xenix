"""Play a recorded follow-up through the desktop's streaming and committed answer views."""

from __future__ import annotations

import json
from collections.abc import Iterator

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from xenix.services import answer_ui
from xenix.services.agent.chatbot_events import ChatbotEvent

from .driver import settle_scenario
from .replay import Replay
from .stream_case import RECORDING


def play_follow_up(replay: Replay) -> Iterator[tuple[QWidget, int]]:
    data = json.loads(RECORDING.read_text(encoding="utf-8"))
    case = data["case"]
    turn = data["turns"][-1]
    request = ChatbotEvent.model_validate(turn["request"])
    preview = ChatbotEvent.model_validate(turn["preview"])
    answer = turn["answer"]
    response = ChatbotEvent.model_validate(
        dict(
            id=turn["responseId"],
            author="assistant",
            kind="text",
            text=answer,
            source_message_ids=turn["messageIds"],
        )
    )
    response.interactive_answer = answer_ui.parse_answer(answer, answer_ui.INSTRUCTIONS)
    if turn["interactive"] and not response.interactive_answer:
        raise ValueError("The recorded answer no longer parses as an interactive document")
    replay.add_thread(case["thread"], case["title"], [request])
    window = replay.window(model_label=data["label"])
    window.resize(1300, 844)
    window.show()
    try:
        timeline = window._thread_detail_view.timeline
        window._history_panel.open_thread(case["thread"])
        settle_scenario(window, lambda: request.id in timeline._event_widgets_by_id)
        stream = turn["stream"]
        for index, (ms, prefix) in enumerate(stream):
            text = answer[:prefix] if isinstance(prefix, int) else prefix
            timeline.apply_chatbot_event(preview.model_copy(update={"text": text}))
            QTest.qWait(35)
            delay = stream[index + 1][0] - ms if index + 1 < len(stream) else 350
            yield window, max(55, min(delay, 500))
        timeline.render_events([request, response])
        if response.interactive_answer:
            panel = timeline._answers[response.id]
            settle_scenario(window, lambda: panel.status == "ready")
        else:
            settle_scenario(window, lambda: response.id in timeline._event_widgets_by_id)
        yield window, 2800
    finally:
        window.close()
