from pathlib import Path

import pytest

from scripts.check_changes import check_changes


@pytest.fixture
def changes(tmp_path: Path) -> Path:
    (tmp_path / "knope.toml").write_text("[packages.desktop]\n[packages.backend]\n", encoding="utf-8")
    (tmp_path / ".changeset").mkdir()
    return tmp_path / ".changeset" / "signup.md"


def test_independent_bumps(changes: Path) -> None:
    changes.write_text("---\ndesktop: patch\nbackend: minor\n---\n登录\n", encoding="utf-8")
    check_changes(changes.parents[1])


@pytest.mark.parametrize(
    "fragment",
    [
        "---\ndesktop: patch\nbakend: minor\n---\n登录",
        "---\ndesktop: feature\n---\n登录",
        "---\nbackend: patch\n---\n ",
        "backend: minor\n登录",
    ],
)
def test_invalid_fragment_is_not_consumed(changes: Path, fragment: str) -> None:
    changes.write_text(fragment, encoding="utf-8")
    with pytest.raises(ValueError, match=changes.name):
        check_changes(changes.parents[1])
    assert changes.read_text(encoding="utf-8") == fragment
