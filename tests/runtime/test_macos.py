from __future__ import annotations

import sys
from pathlib import Path

import pytest

from xenix.consumer_credentials import Credential, user_credentials
from xenix.single_instance import SingleInstanceError, lock_workspace

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS desktop integration")


def test_workspace_lock_releases_and_allows_other_homes(tmp_path: Path):
    name = tmp_path / "one"
    first = lock_workspace(name)
    try:
        with pytest.raises(SingleInstanceError):
            lock_workspace(name)
        lock_workspace(tmp_path / "two").close()
    finally:
        first.close()
    lock_workspace(name).close()


def test_keychain_session_scoping_clear_and_failure(monkeypatch):
    from keyring.backends.macOS import Keyring
    from keyring.errors import KeyringLocked

    from xenix.macos_credentials import MacCredentials

    storage = {}
    monkeypatch.setattr(Keyring, "get_password", lambda self, service, account: storage.get((service, account)))
    monkeypatch.setattr(
        Keyring, "set_password", lambda self, service, account, value: storage.update({(service, account): value})
    )
    monkeypatch.setattr(Keyring, "delete_password", lambda self, service, account: storage.pop((service, account)))
    api = "https://a.invalid"
    store = user_credentials(api)
    assert isinstance(store, MacCredentials)
    assert store.read() is None
    secret = Credential("account", "x" * 43)
    store.write(secret)
    assert MacCredentials(api).read() == secret
    assert MacCredentials("https://b.invalid").read() is None
    store.clear()
    store.clear()
    assert not storage
    store.write(Credential("account", "bad"))
    with pytest.raises(OSError, match="Invalid"):
        store.read()
    assert not storage

    def denied(*args):
        raise KeyringLocked("denied")

    monkeypatch.setattr(Keyring, "get_password", denied)
    with pytest.raises(OSError, match="Keychain"):
        store.read()


@pytest.mark.parametrize("automatic", [True, False])
def test_macos_does_not_offer_the_windows_ocr_runtime(app_paths, automatic):
    from xenix.application_composition import _desktop_ocr

    assert _desktop_ocr(app_paths, automatic=automatic) is None


def test_smoke_uses_offscreen_without_changing_normal_launch(monkeypatch, tmp_path):
    import os

    from xenix.main import main

    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path))
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    platforms = []

    def record_launch(*, smoke_test, consumer):
        platforms.append(os.environ.get("QT_QPA_PLATFORM"))
        return 0

    monkeypatch.setattr("xenix.app.run", record_launch)
    assert main([]) == 0
    assert main(["--smoke-test"]) == 0
    assert platforms == [None, "offscreen"]


def test_native_vision_text_boxes_and_workspace_boundary(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    from xenix.exceptions import ValidationError
    from xenix.services.vision_ocr import VisionOcrService

    service = VisionOcrService()
    assert service.is_ready()
    image = Image.new("RGB", (1200, 270), "white")
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 100)
    ImageDraw.Draw(image).text((35, 35), "BOARDING PASS", font=font, fill="black")
    source = tmp_path / "图像.png"
    image.save(source)
    with service.open_session(allowed_root=tmp_path, log_path=tmp_path / "unused") as session:
        with pytest.raises(ValidationError):
            session.recognize(source, output_path=tmp_path.parent / "outside.json")
        result = session.recognize(source, output_path=tmp_path / "ocr.json")
        assert "BOARDING" in " ".join(region["text"] for region in result["regions"])
        left, top = result["regions"][0]["polygon"][0]
        assert 0 <= left < 100 and 0 <= top < 90
        assert session.runtime_descriptor.to_payload()["engine"] == "apple-vision"


def test_sparkle_controller_schedules_then_checks_on_request(qtbot, monkeypatch):
    from unittest.mock import Mock

    from PySide6.QtWidgets import QWidget

    from xenix.ui import macos_update

    owner = QWidget()
    qtbot.addWidget(owner)
    library = Mock()
    load = Mock(return_value=library)
    monkeypatch.setattr(macos_update, "load_updater", load)
    controller = macos_update.MacUpdateController(owner, Path("test"))
    controller.start_background_check()
    controller.request_update()
    controller.shutdown()
    controller.request_update()
    load.assert_called_once()
    assert [call.args for call in library.xenix_update.call_args_list] == [(False,), (True,)]
