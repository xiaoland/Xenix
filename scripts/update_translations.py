from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo

from compile_translations import supported_translation_names


def _resolve_lupdate() -> Path:
    import PySide6

    names = ("lupdate.exe", "lupdate") if sys.platform == "win32" else ("lupdate", "lupdate.exe")
    search_dirs = (
        Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.LibraryExecutablesPath)),
        Path(PySide6.__file__).resolve().parent,
    )
    for directory in search_dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    raise SystemExit("lupdate is not available in the active PySide6 installation.")


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    source_root = project_root / "src" / "xenix"
    translations_root = source_root / "translations"
    translations_root.mkdir(parents=True, exist_ok=True)
    source_files = [str(path) for path in sorted(source_root.rglob("*.py"))]

    command = _resolve_lupdate()

    subprocess.run(
        [
            command,
            *source_files,
            "-extensions",
            "py",
            "-ts",
            *(str(translations_root / name) for name in sorted(supported_translation_names(project_root))),
        ],
        check=True,
        cwd=project_root,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
