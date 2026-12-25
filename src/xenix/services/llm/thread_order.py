"""Sidebar order for conversations: pinned first, then a manual or creation-time rank."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar


class OrderedThread(Protocol):
    id: int
    created_at: datetime


_Thread = TypeVar("_Thread")


def _epoch(value: datetime | None) -> float:
    if value is None:
        return 0.0
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def order_key(thread: Any) -> float:
    """A dragged conversation keeps its manual rank; others follow their creation time."""
    rank = getattr(thread, "display_rank", None)
    return float(rank) if rank is not None else _epoch(getattr(thread, "created_at", None))


def is_pinned(thread: Any) -> bool:
    return getattr(thread, "pinned_at", None) is not None


def arrange(threads: Iterable[_Thread]) -> list[_Thread]:
    """Pinned conversations lead; each section runs from the highest rank down."""
    return sorted(threads, key=lambda thread: (not is_pinned(thread), -order_key(thread), -getattr(thread, "id", 0)))


def rank_between(above: float | None, below: float | None) -> float | None:
    """A rank strictly between two neighbours, or None when floating point has run out of room."""
    if above is None and below is None:
        return None
    if above is None:
        return float(below) + 1.0  # type: ignore[arg-type]
    if below is None:
        return float(above) - 1.0
    middle = (above + below) / 2
    return middle if below < middle < above else None


def spaced_ranks(group: Sequence[Any], top: float) -> list[float]:
    """Evenly spaced ranks that keep a section's current order, starting at `top`."""
    return [top - index for index in range(len(group))]
