"""Which product edition this process runs.

The consumer edition signs in to Xenix AI; the enterprise edition brings its own model configuration.
"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication

_consumer = False

# Consumer preference: while this file exists in the config directory, new conversations
# keep their first message as the title instead of a name from Xenix AI.
AUTOMATIC_TITLES_OFF_FILE = "automatic-titles.off"


def set_consumer(consumer: bool) -> None:
    global _consumer
    _consumer = consumer


def is_enterprise() -> bool:
    return not _consumer


def enterprise_label() -> str:
    return QCoreApplication.translate("EditionBadge", "Enterprise")
