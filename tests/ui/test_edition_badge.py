from __future__ import annotations

import pytest
from PySide6.QtWidgets import QWidget

from tests.support.ui_queries import find_controls
from xenix.edition import set_consumer
from xenix.ui.about_dialog import AboutDialog
from xenix.ui.conversation.draft_welcome import DraftWelcome
from xenix.ui.startup_splash import StartupSplash


@pytest.fixture
def edition():
    yield set_consumer
    set_consumer(False)


def badges(widget: QWidget) -> list[QWidget]:
    return [badge for badge in find_controls(widget, "edition.badge") if badge.isVisible()]


@pytest.mark.parametrize("consumer", [False, True])
def test_only_the_enterprise_edition_is_marked_beside_the_product_name(qtbot, app_paths, edition, consumer):
    edition(consumer)
    about = AboutDialog(paths=app_paths, log_path=app_paths.logs / "xenix.log", db_path=app_paths.state / "xenix.db",
                        software_updates_available=False)
    welcome = DraftWelcome()
    for widget in (about, welcome):
        qtbot.addWidget(widget)
        widget.show()
    expected = [] if consumer else ["Enterprise"]
    assert [badge.text() for badge in badges(about)] == expected
    assert [badge.text() for badge in badges(welcome)] == expected

    splash = StartupSplash()
    try:
        root = splash.rootObject()
        assert root.property("editionText") == ("" if consumer else "Enterprise")
        assert root.property("tagline") == "The data agent for your business"
    finally:
        splash.close()
        splash.deleteLater()
