"""Operator-run SMS and payment scenario, separate from the unattended test suite."""
import os
import re

from PySide6.QtWidgets import QApplication

from tests.runtime.consumer_live import journey


def test_attended_purchase(qtbot, app_paths, tmp_path, monkeypatch):
    from infra.consumer.ops.target import api, gateway

    assert QApplication.platformName() != "offscreen"
    address = os.environ["XENIX_LIVE_PHONE"]
    assert re.fullmatch(r"1[3-9][0-9]{9}", address)
    assert int(os.environ["XENIX_PAYMENT_FEN"]) > 0
    journey(qtbot, app_paths, tmp_path, monkeypatch, api, gateway, address, None)
