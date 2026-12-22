"""Prepare pinned Windows answer dependencies once per lockfile or clean packaging stage."""

from pathlib import Path
import shutil
import subprocess
import sys


def main() -> None:
    if sys.platform != "win32":
        return
    source = Path(__file__).resolve().parent / "answer_ui"
    target = source.parents[1] / ".runtime" / "answer-ui"
    target.mkdir(parents=True, exist_ok=True)
    manifests = ("package.json", "package-lock.json")
    stamp = target / ".installed"
    modules = target / "node_modules"
    assets = ("node-win-x64/bin/node.exe", "typescript/lib/typescript.js", "quickjs-emscripten/package.json")
    if (
        not stamp.is_file()
        or any(not (modules / name).is_file() for name in assets)
        or any(not (target / name).is_file() or (source / name).read_bytes() != (target / name).read_bytes()
               for name in manifests)
    ):
        stamp.unlink(missing_ok=True)
        for name in manifests:
            shutil.copyfile(source / name, target / name)
        subprocess.run(
            [shutil.which("npm.cmd") or "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=target, check=True,
        )
        stamp.touch()
    worker = target / "worker.cjs"
    if not worker.is_file() or worker.read_bytes() != (source / worker.name).read_bytes():
        shutil.copyfile(source / worker.name, worker)


if __name__ == "__main__":
    main()
