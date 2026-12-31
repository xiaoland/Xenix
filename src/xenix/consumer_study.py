"""Optional consumer feedback. Only submissions started here can acquire subsequent actions."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import logging
from pathlib import Path
import re
from time import monotonic
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from .build_info import CONSUMER_NOTICE
from .consumer_api import inputs, operations
from .services.agent.chatbot_events import ChatbotEvent
from .services.agent.contracts import SubmitUserTurnInput

if TYPE_CHECKING:
    from .consumer import ConsumerSession

_log = logging.getLogger(__name__)
type Gesture = Literal["copied", "interacted", "opened_work", "follow_up", "revised"]


@dataclass
class Turn:
    id: str
    start: float
    previous: str | None = None
    first_activity: int | None = None

    def elapsed(self) -> int:
        return round(1000 * (monotonic() - self.start))


class ResponseStudy:
    """Keep only identifiers and timings in memory, never reload an old conversation for upload."""

    def __init__(self, session: ConsumerSession, config: Path) -> None:
        self.session = session
        service = sha256(session.api_url.encode()).hexdigest()[:16]
        self.path = config / f"share-responses-{service}"
        try:
            self.choice = self.path.read_text() == "yes"
        except FileNotFoundError:
            self.choice = True
        except OSError:
            self.choice = False
            _log.exception("Cannot read response sharing preference")
        self._running: dict[str, Turn] = {}
        self._latest: dict[int, Turn] = {}
        self._questions: dict[tuple[int, int], Turn] = {}
        self._messages: dict[tuple[int, int], Turn] = {}
        self._events: dict[tuple[int, str], Turn] = {}
        self._account = self._owner()
        session.changed.connect(self._check_owner)

    def _owner(self) -> str | None:
        return self.session.active.account.id if self.session.active else None

    def _check_owner(self) -> None:
        owner = self._owner()
        if self._account != owner:
            self._clear()
            self._account = owner

    def _clear(self) -> None:
        self._running.clear()
        self._latest.clear()
        self._questions.clear()
        self._messages.clear()
        self._events.clear()

    def select(self, share: bool) -> None:
        if not share:
            self._clear()
        self.choice = share
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("yes" if share else "no")

    def begin(self, key: str, turn_id: str, thread: int, edit: int | None, *, queued: bool) -> None:
        if not self.choice or not self._owner():
            return
        previous = self._latest.pop(thread, None)
        if edit is not None:
            previous = self._questions.get((thread, edit))
        elif queued:
            previous = None
        if previous:
            self._send(previous, "revised" if edit is not None else "follow_up")
        self._running[key] = Turn(turn_id, monotonic(), previous.id if previous else None)

    def activity(self, key: str) -> None:
        turn = self._running.get(key)
        if turn and turn.first_activity is None:
            turn.first_activity = turn.elapsed()

    def finish(
        self, key: str, request: SubmitUserTurnInput, events: list[ChatbotEvent],
        *, visible: bool, stopped: bool = False, failed: bool = False,
    ) -> None:
        turn = self._running.pop(key, None)
        thread = request.thread_id
        if not turn or thread is None:
            return
        # Snapshots contain the whole thread, including hidden work and older answers.
        latest = next((i for i in range(len(events) - 1, -1, -1) if events[i].author == "user"), None)
        current = events[latest:] if latest is not None else []
        reply = next((e for e in reversed(current) if e.author == "assistant" and e.kind == "text"), None)
        interactive = reply.interactive_answer if reply else None
        answer = interactive.prose if interactive else (reply.text or "") if reply else ""
        for event in current:
            self._events[thread, event.id] = turn
            if event.author == "user" or event is reply:
                index = self._questions if event.author == "user" else self._messages
                for message in event.source_message_ids:
                    index[thread, message] = turn
        outcome: Literal["completed", "failed", "stopped"] = (
            "stopped" if stopped else "failed" if failed or not reply or reply.status == "failed" else "completed"
        )
        if outcome == "completed":
            self._latest[thread] = turn
        response: inputs.Response = {
            "prompt": request.text, "answer": answer,
            "model": (request.fq_model_key or "chat").removeprefix("xenix-cloud/"),
            "format": "interactive" if interactive and not interactive.disabled else
                      "table" if re.search(r"(?m)^ *[|]? *:?-{3,}:? *[|]", answer) else "text" if answer else "none",
            "tools": sum(e.kind == "tool" for e in current),
            "attachments": len(request.dataset_attachments) + len(request.source_attachments),
            "visible": visible, "firstActivityMs": turn.first_activity,
        }
        if turn.previous:
            response["previousTurnId"] = turn.previous
        self._send(turn, outcome, response)

    def action(self, thread: int | None, item: int | str, action: Gesture) -> None:
        if thread is None:
            return
        turn = self._messages.get((thread, item)) if isinstance(item, int) else self._events.get((thread, item))
        if turn:
            self._send(turn, action)

    def _send(
        self, turn: Turn, action: Gesture | Literal["completed", "failed", "stopped"],
        response: inputs.Response | None = None,
    ) -> None:
        if not self.choice or not self._account or self._account != self._owner():
            return
        event: inputs.ResponseEventRequest = {
            "eventId": str(uuid4()), "action": action, "turnId": turn.id,
            "elapsedMs": turn.elapsed(), "notice": CONSUMER_NOTICE,
        }
        if response:
            event["response"] = response
        try:
            self.session.send(
                operations.record_response_event(body=event), lambda _: None,
                lambda code: _log.warning("Response feedback %s %s failed: %s", turn.id, action, code),
            )
        except (OSError, RuntimeError, ValueError):
            _log.exception("Could not send feedback for turn %s", turn.id)
