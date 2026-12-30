import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts.compile_translations import compile_translations, supported_translation_names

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


def test_compile_repairs_only_changed_outputs_and_preserves_last_good_batch(tmp_path: Path) -> None:
    source = tmp_path / "src" / "xenix" / "translations"
    source.mkdir(parents=True)
    message = (
        '<TS version="2.1"><context><name>Sample</name><message>'
        '<source>File</source><translation>Document</translation></message></context></TS>'
    )
    for name in supported_translation_names(tmp_path):
        (source / name).write_text(message, encoding="utf-8")

    compile_translations(tmp_path)
    outputs = {ts.with_suffix(".qm") for ts in source.glob("*.ts")}
    original = {path: path.read_bytes() for path in outputs}
    assert all(original.values())
    for path in outputs:
        os.utime(path, (1_700_000_000, 1_700_000_000))
    mtimes = {path: path.stat().st_mtime_ns for path in outputs}
    damaged = source / "xenix_en_US.qm"
    damaged.write_bytes(bytes(len(original[damaged])))
    changed = source / "xenix_zh_CN.ts"
    changed.write_text(message.replace("Document", "文件"), encoding="utf-8")
    compile_translations(tmp_path)
    assert damaged.read_bytes() == original[damaged]
    assert changed.with_suffix(".qm").read_bytes() != original[changed.with_suffix(".qm")]
    assert {path for path in outputs if path.stat().st_mtime_ns != mtimes[path]} == {damaged, changed.with_suffix(".qm")}

    valid = {path: path.read_bytes() for path in outputs}
    damaged.with_suffix(".ts").write_text(message.replace("Document", "Different"), encoding="utf-8")
    invalid = source / "xenix_zh_TW.ts"
    invalid.write_text("<TS>", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        compile_translations(tmp_path)
    assert {path: path.read_bytes() for path in outputs} == valid
    invalid.unlink()
    with pytest.raises(SystemExit, match="xenix_zh_TW.ts"):
        compile_translations(tmp_path)
