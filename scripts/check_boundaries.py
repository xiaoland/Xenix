"""Check import boundaries and contributor-facing test references without importing Xenix."""

from __future__ import annotations

import argparse
import ast
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SOURCE = Path("src/xenix")
_SERVICES = _SOURCE / "services"
_MAX_LINES = 1000
_TEST_REFERENCE = re.compile(r"(?<![\w./-])(?:\.\.?/)*tests/(?:[\w.-]+/)*[\w.-]+\.py\b")
_BANNED_IMPORTS = {
    _SERVICES: ("PySide6", "qtawesome", "xenix.ui"),
    _SERVICES / "llm": ("xenix.services.agent",),
    _SOURCE / "ui": ("xenix.services.storage", "sqlalchemy", "sqlmodel", "sqlite3"),
    Path("tests"): (
        "xenix.services.agent._model_tools",
        "xenix.services.agent._analysis_tools",
        "xenix.services.agent._data_tools",
    ),
}


def _imports(path: Path, tree: ast.Module) -> Iterator[tuple[int, str]]:
    package = path.parts[1:-1] if path.is_relative_to(_SOURCE) else path.parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            anchor = package[: len(package) + 1 - node.level] if node.level else ()
            base = ".".join((*anchor, node.module) if node.module else anchor)
            for alias in node.names:
                yield node.lineno, f"{base}.{alias.name}"


def source_errors(path: Path, source: str) -> Iterator[str]:
    if path.is_relative_to(_SOURCE) and (lines := len(source.splitlines())) > _MAX_LINES:
        yield f"{path}: {lines} lines exceeds the {_MAX_LINES}-line module limit"
    forbidden = tuple(
        name for owner, names in _BANNED_IMPORTS.items() if path.is_relative_to(owner) for name in names
    )
    if not forbidden:
        return
    is_test = path.is_relative_to("tests")
    tree = ast.parse(source, filename=str(path), type_comments=is_test)
    for ignored in tree.type_ignores:
        yield f"{path}:{ignored.lineno}: test type suppression {ignored.tag} hides a contract mismatch"
    for line, module in _imports(path, tree):
        if is_test and re.fullmatch(r"tests\.(?:\w+\.)*test_\w+\._\w+", module):
            yield f"{path}:{line}: private test helper {module} belongs in a shared fixture module"
        for name in forbidden:
            if module == name or module.startswith(name + "."):
                yield f"{path}:{line}: forbidden import {module} (boundary: {name})"


def document_errors(root: Path, path: Path, source: str) -> Iterator[str]:
    for lineno, line in enumerate(source.splitlines(), 1):
        if path.is_relative_to("docs/40-deployment") and re.search(
            r"\btasks/", line.replace("artifacts/knowledge/tasks/", "")
        ):
            yield f"{path}:{lineno}: deployment runbook references volatile tasks/"
        for match in _TEST_REFERENCE.finditer(line):
            target = match.group()
            folder = path.parent if target.startswith(".") or line[:match.start()].endswith("](") else Path()
            if not (root / folder / target).is_file():
                yield f"{path}:{lineno}: missing test {target}"


def _repository_paths() -> Iterator[Path]:
    for directory in (_SOURCE, Path("tests")):
        yield from (ROOT / directory).rglob("*.py")
    for name in ("README.md", "CONTRIBUTING.md", "DESIGN.md", "AGENTS.md"):
        yield ROOT / name
    yield from (ROOT / "docs").rglob("*.md")
    for name in ("src", "tests", "scripts", ".github"):
        yield from (ROOT / name).rglob("AGENTS.md")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="*", help="Python or Markdown files (default: full scan)")
    args = parser.parse_args()
    failures = 0
    files = 0
    for file in sorted(args.paths or _repository_paths()):
        file = file.resolve()
        if not file.is_relative_to(ROOT) or not file.is_file() or file.suffix not in {".py", ".md"}:
            parser.error(f"expected a repository Python or Markdown file: {file}")
        path = file.relative_to(ROOT)
        source = file.read_text(encoding="utf-8")
        errors = document_errors(ROOT, path, source) if path.suffix == ".md" else source_errors(path, source)
        files += 1
        for error in errors:
            print(error)
            failures += 1
    print(f"Repository boundaries: {files} files, {failures} violations")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
