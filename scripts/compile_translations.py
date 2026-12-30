from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from PySide6.QtCore import QLibraryInfo


def _resolve_lrelease() -> Path:
    import PySide6

    names = ("lrelease.exe", "lrelease") if sys.platform == "win32" else ("lrelease", "lrelease.exe")
    search_dirs = (
        Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.LibraryExecutablesPath)),
        Path(PySide6.__file__).resolve().parent,
    )
    for directory in search_dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    raise SystemExit("lrelease is not available in the active PySide6 installation.")


def supported_translation_names(project_root: Path) -> frozenset[str]:
    source_root = project_root / "src"
    sys.path.insert(0, str(source_root))
    try:
        from xenix.i18n import SUPPORTED_LOCALES, TRANSLATION_BASENAME
    finally:
        sys.path.remove(str(source_root))
    return frozenset(
        f"{TRANSLATION_BASENAME}_{locale_code}.ts"
        for locale_code in SUPPORTED_LOCALES
    )


def compile_translations(project_root: Path) -> None:
    translations_root = project_root / "src" / "xenix" / "translations"
    ts_paths = sorted(translations_root.glob("*.ts"))
    if not ts_paths:
        raise SystemExit("No translation source files were found.")
    found_names = {path.name for path in ts_paths}
    missing_names = sorted(supported_translation_names(project_root) - found_names)
    if missing_names:
        raise SystemExit(
            "Translation sources are missing for supported locales: "
            + ", ".join(missing_names)
        )

    # lrelease accepts all source files in one invocation and emits a sibling
    # .qm for each. Stage the batch before replacing any working translations.
    with TemporaryDirectory(dir=project_root) as temp:
        staged = [Path(shutil.copyfile(path, Path(temp) / path.name)) for path in ts_paths]
        subprocess.run([_resolve_lrelease(), *staged], check=True, cwd=project_root, stdout=subprocess.DEVNULL)
        outputs = [path.with_suffix(".qm") for path in staged]
        for output in outputs:
            if not output.is_file() or not output.stat().st_size:
                raise SystemExit(f"Translation compiler did not produce a non-empty output: {output.name}")
        for output in outputs:
            target = translations_root / output.name
            if not target.is_file() or target.read_bytes() != output.read_bytes():
                # On Windows a rename preserves the temporary directory's private ACL.
                # Create the replacement next to the catalog so desktop users inherit access.
                with NamedTemporaryFile(dir=translations_root, delete=False) as sibling:
                    sibling.write(output.read_bytes())
                replacement = Path(sibling.name)
                try:
                    replacement.replace(target)
                finally:
                    replacement.unlink(missing_ok=True)
                print(f"Updated {target.name}")


if __name__ == "__main__":
    compile_translations(Path(__file__).resolve().parents[1])
