from __future__ import annotations

from collections.abc import Iterator
from queue import Queue
from threading import Event, Thread, current_thread

import pytest

from xenix.services.agent.contracts import AgentHarnessStreamEvent, LiveChatEvent, SubmitUserTurnInput
from xenix.services.agent.chatbot_events import ChatbotEventStatus, build_thinking_chatbot_event
from xenix.ui.conversation.execution import ThreadedSubmissionExecutor


def _thinking() -> LiveChatEvent:
    return LiveChatEvent(
        kind="thinking", client_submission_id="generation-1", thread_id=101, pending_message_id=102,
        chatbot_event=build_thinking_chatbot_event(pending_message_id=102, status=ChatbotEventStatus.IN_PROGRESS),
    )


def _submission(generation: str = "generation-1") -> SubmitUserTurnInput:
    return SubmitUserTurnInput(text="Hello", client_submission_id=generation)


def _join_worker(worker: Thread) -> None:
    assert worker is not current_thread()
    worker.join(timeout=5)
    assert not worker.is_alive()


def test_threaded_executor_delivers_events_asynchronously() -> None:
    workers: Queue[Thread] = Queue()
    results: list[AgentHarnessStreamEvent | Exception] = []
    expected = _thinking()

    def stream(_submission: SubmitUserTurnInput) -> Iterator[AgentHarnessStreamEvent]:
        workers.put(current_thread())
        yield expected

    executor = ThreadedSubmissionExecutor()
    executor.start(
        _submission(), stream=stream, on_event=results.append, on_failure=lambda _, error: results.append(error)
    )

    _join_worker(workers.get(timeout=5))
    assert results == [expected]


def test_threaded_executor_reports_failure_with_original_generation() -> None:
    workers: Queue[Thread] = Queue()
    results: list[AgentHarnessStreamEvent | tuple[str, Exception]] = []
    fault = RuntimeError("stream broke")

    def stream(_submission: SubmitUserTurnInput) -> Iterator[AgentHarnessStreamEvent]:
        workers.put(current_thread())
        raise fault

    executor = ThreadedSubmissionExecutor()
    executor.start(
        _submission("generation-42"), stream=stream,
        on_event=results.append, on_failure=lambda generation, error: results.append((generation, error)),
    )
    _join_worker(workers.get(timeout=5))
    assert results == [("generation-42", fault)]


def test_shutdown_suppresses_later_callbacks_and_rejects_new_work() -> None:
    workers: Queue[Thread] = Queue()
    allow_yield = Event()
    callback_delivered = Event()

    def stream(_submission: SubmitUserTurnInput) -> Iterator[AgentHarnessStreamEvent]:
        workers.put(current_thread())
        assert allow_yield.wait(5)
        yield _thinking()

    def on_event(_event: AgentHarnessStreamEvent) -> None:
        callback_delivered.set()

    def on_failure(_generation: str, _error: Exception) -> None:
        callback_delivered.set()

    executor = ThreadedSubmissionExecutor()
    executor.start(_submission(), stream=stream, on_event=on_event, on_failure=on_failure)
    worker = workers.get(timeout=5)

    executor.shutdown()
    allow_yield.set()

    _join_worker(worker)
    assert not callback_delivered.is_set()
    with pytest.raises(RuntimeError, match="shut down"):
        executor.start(_submission("generation-2"), stream=stream, on_event=on_event, on_failure=on_failure)
