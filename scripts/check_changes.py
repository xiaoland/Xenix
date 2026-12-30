"""Reject mistyped package names before Knope consumes the change files."""

from __future__ import annotations

import tomllib
from pathlib import Path

import yaml


def check_changes(root: Path) -> None:
    packages = tomllib.loads((root / "knope.toml").read_text(encoding="utf-8"))["packages"]
    for path in sorted((root / ".changeset").glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0] != "---" or "---" not in lines[1:]:
            raise ValueError(f"{path.name}: missing change file header")
        end = lines.index("---", 1)
        bumps = yaml.safe_load("\n".join(lines[1:end]))
        if not isinstance(bumps, dict) or not bumps or not all(
            name in packages and bump in ("major", "minor", "patch") for name, bump in bumps.items()
        ):
            raise ValueError(f"{path.name}: expected major, minor or patch for {', '.join(packages)}")
        if not any(line.strip() for line in lines[end + 1:]):
            raise ValueError(f"{path.name}: empty release note")


if __name__ == "__main__":
    check_changes(Path(__file__).resolve().parents[1])
