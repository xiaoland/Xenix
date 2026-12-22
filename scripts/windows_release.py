"""Resolve Windows publication identities from the same inventory as Velopack."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class WindowsRelease:
    edition: str
    pack_id: str
    channel: str
    executable: str

    @property
    def subdirectory(self) -> str:
        return "consumer/" if self.edition == "consumer" else ""

    @property
    def prefix(self) -> str:
        return "published/" + self.subdirectory

    @property
    def feeds(self) -> tuple[str, str, str]:
        return (f"RELEASES-{self.channel}", f"assets.{self.channel}.json", f"releases.{self.channel}.json")


def windows_release(edition: str) -> WindowsRelease:
    config = tomllib.loads(Path(__file__).resolve().parents[1].joinpath("release.toml").read_text(encoding="utf-8"))
    if edition not in ("consumer", "self-hosted"):
        raise ValueError("Expected a Windows desktop edition")
    app = config["application"] | config["editions"][edition]
    return WindowsRelease(edition, app["pack_id"], app["channel"], app["main_exe"])
