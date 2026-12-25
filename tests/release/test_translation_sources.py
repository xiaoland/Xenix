from pathlib import Path
from xml.etree import ElementTree

import pytest

TRANSLATIONS = Path(__file__).resolve().parents[2] / "src" / "xenix" / "translations"


@pytest.mark.parametrize("locale", ["zh_CN", "zh_TW", "ja_JP", "en_US"])
def test_translation_source_is_a_complete_document(locale: str) -> None:
    root = ElementTree.parse(TRANSLATIONS / f"xenix_{locale}.ts").getroot()

    assert root.tag == "TS"
    assert root.findall("context/message")


@pytest.mark.parametrize("locale", ["zh_CN", "zh_TW", "ja_JP"])
def test_shipped_locales_translate_every_string(locale: str) -> None:
    root = ElementTree.parse(TRANSLATIONS / f"xenix_{locale}.ts").getroot()
    unfinished = [
        message.findtext("source")
        for message in root.iter("message")
        if (translation := message.find("translation")) is not None
        and translation.get("type") == "unfinished"
    ]

    assert unfinished == []
