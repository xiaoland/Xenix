from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts import agent_skills


def test_interrupted_generation_preserves_last_readable_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    skills = tmp_path / "skills"
    catalog = skills / "catalog.json"
    monkeypatch.setattr(agent_skills, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_skills, "SKILLS_ROOT", skills)
    monkeypatch.setattr(agent_skills, "CATALOG_PATH", catalog)
    source = skills / "demo" / "SKILL.md"
    source.parent.mkdir(parents=True)
    example = "---\nname: demo\ndescription: Test skill\n---\nRead the data.\n"
    source.write_text(example, encoding="utf-8")
    agent_skills.generate_catalog()
    original = catalog.read_bytes()
    assert json.loads(original)["skills"][0]["body"] == "Read the data.\n"
    os.utime(catalog, (1_700_000_000, 1_700_000_000))
    modified = catalog.stat().st_mtime_ns
    agent_skills.generate_catalog()
    assert catalog.stat().st_mtime_ns == modified

    def interrupted(path: Path, data: bytes) -> int:
        with path.open("wb") as file:
            file.write(data[:8])
        raise OSError("disk full")

    source.write_text(example.replace("Read", "Check"), encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", interrupted)
        with pytest.raises(OSError, match="disk full"):
            agent_skills.generate_catalog()
    assert catalog.read_bytes() == original
    assert set(skills.iterdir()) == {catalog, source.parent}
    agent_skills.generate_catalog()
    assert json.loads(catalog.read_bytes())["skills"][0]["body"] == "Check the data.\n"
