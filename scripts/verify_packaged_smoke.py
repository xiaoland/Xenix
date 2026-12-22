from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from build_knowledge_ocr_runtime import download_locked, load_lock


_SENSITIVE_ENVIRONMENT_FRAGMENTS = (
    "API_KEY",
    "AUTHORIZATION",
    "HEADERS",
    "PASSWORD",
    "SECRET",
    "TOKEN",
)
_KNOWLEDGE_MARKER_FIELDS = (
    "anydoc_rust_parser",
    "canonical_zstd",
    "document_removal",
    "docling_ir",
    "import_worker_spawn",
    "lancedb",
    "paddle_native_activation",
    "paddle_native_deployment",
    "paddle_native_retrieval",
    "vision_native_retrieval",
    "pdfium_render",
    "pikepdf",
    "same_sha_reimport",
    "schema_version",
    "spawned_docx_import",
    "spawned_pdf_import",
    "spawned_pptx_import",
)


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--executable",
        default=None,
        help="Path to the packaged executable. Defaults to the host architecture self-hosted application.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=240.0,
        help="Maximum time to wait for each packaged smoke process.",
    )
    parser.add_argument(
        "--verify-offline-reuse",
        action="store_true",
        help="Launch again with no vector archive and require the cached index engine.",
    )
    return parser


def resolve_executable(explicit_path: str | None) -> Path:
    if explicit_path:
        return Path(explicit_path).resolve()

    project_root = Path(__file__).resolve().parents[1]
    if sys.platform == "darwin":
        return project_root / "dist" / f"macos-{platform.machine()}" / "Xenix.app" / "Contents" / "MacOS" / "xenix"
    return (project_root / "dist" / "xenix" / "xenix.exe").resolve()


def packaged_smoke_failure_diagnostic(
    runtime_root: Path,
    environment: dict[str, str],
) -> dict[str, object]:
    replacements = [
        value
        for key, value in environment.items()
        if value
        and len(value) >= 4
        and any(fragment in key.upper() for fragment in _SENSITIVE_ENVIRONMENT_FRAGMENTS)
    ]

    def sanitize(value: object, *, limit: int) -> str:
        text = str(value).replace(str(runtime_root), "<runtime>")
        for secret in replacements:
            text = text.replace(secret, "***")
        return text[:limit]

    errors: list[dict[str, str]] = []
    log_path = runtime_root / "logs" / "xenix.log"
    if log_path.is_file():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines[-200:]:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or str(event.get("level", "")).lower() not in {
                "critical",
                "error",
            }:
                continue
            errors.append(
                {
                    key: sanitize(event[key], limit=8_000 if key == "exception" else 500)
                    for key in ("event", "exception", "level", "logger")
                    if event.get(key) not in (None, "")
                }
            )
    marker: dict[str, object] = {}
    marker_path = runtime_root / "state" / "knowledge-smoke.json"
    if marker_path.is_file():
        try:
            raw_marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw_marker = {}
        if isinstance(raw_marker, dict):
            marker = {
                key: raw_marker[key]
                for key in _KNOWLEDGE_MARKER_FIELDS
                if key in raw_marker
            }
    return {
        "error_events": errors[-5:],
        "knowledge_marker": marker,
        "log_present": log_path.is_file(),
        "marker_present": marker_path.is_file(),
        "schema_version": 1,
    }


def _run_frozen_checks(
    executable: Path, runtime_root: Path, environment: dict[str, str], *, timeout: float,
) -> None:
    try:
        subprocess.run(
            [str(executable), "--smoke-test"],
            cwd=executable.parent,
            env=environment,
            timeout=timeout,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        diagnostic = packaged_smoke_failure_diagnostic(runtime_root, environment)
        print(
            "packaged_smoke_diagnostic=" + json.dumps(diagnostic, ensure_ascii=True, sort_keys=True),
            file=sys.stderr,
            flush=True,
        )
        raise


def _prepare_ocr_smoke_inputs(environment: dict[str, str]) -> bool:
    project_root = Path(__file__).resolve().parents[1]
    catalog_path = project_root / "dist" / "knowledge-ocr" / "runtime_catalog.json"
    if catalog_path.is_file():
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        artifact_name = str(catalog.get("artifact_name") or "")
        candidate = catalog_path.parent / artifact_name
        if candidate.is_file() and candidate.name == artifact_name:
            environment["XENIX_KNOWLEDGE_OCR_SMOKE_ARCHIVE"] = str(candidate.resolve())
            lock = load_lock()
            golden_image = download_locked(
                "golden_image",
                lock.downloads["golden_image"],
                project_root / "build" / "knowledge-ocr" / "downloads",
            )
            environment["XENIX_KNOWLEDGE_OCR_SMOKE_IMAGE"] = str(
                golden_image.resolve()
            )
            return True
    return False


def _verify_runtime_evidence(runtime_root: Path, *, check_ocr: bool) -> None:
    expected_paths = [
        runtime_root / "config",
        runtime_root / "logs",
        runtime_root / "cache",
        runtime_root / "state",
        runtime_root / "temp",
        runtime_root / "artifacts",
        runtime_root / "state" / "xenix.db",
        runtime_root / "state" / "knowledge-smoke.json",
        runtime_root / "logs" / "xenix.log",
    ]
    missing = [path for path in expected_paths if not path.exists()]
    if missing:
        joined = ", ".join(str(path) for path in missing)
        raise RuntimeError(f"Packaged smoke test did not create expected runtime artifacts: {joined}")
    marker = json.loads((runtime_root / "state" / "knowledge-smoke.json").read_text())
    required = {
        "lancedb": "activate and query the on-demand vector runtime",
        "anydoc_rust_parser": "execute the AnyDoc Rust parser",
        "spawned_docx_import": "import DOCX through the spawned Knowledge worker",
        "spawned_pdf_import": "import and index PDF through the Knowledge pipeline",
        "spawned_pptx_import": "import PPTX through the spawned Knowledge worker",
        "document_removal": "remove a Knowledge document through its lifecycle service",
        "same_sha_reimport": "re-import removed Knowledge content as a fresh identity",
    }
    if sys.platform == "darwin":
        required["vision_native_retrieval"] = "retrieve image and scanned PDF text with Apple Vision"
    elif check_ocr:
        required.update({
            "paddle_native_activation": "activate the native Knowledge OCR archive",
            "paddle_native_retrieval": "retrieve text from the native OCR import",
        })
    for field, operation in required.items():
        if marker.get(field) is not True:
            raise RuntimeError(f"Packaged smoke did not {operation}.")


def main() -> int:
    args = build_argument_parser().parse_args()
    executable = resolve_executable(args.executable)
    if not executable.is_file():
        raise FileNotFoundError(f"Packaged executable not found: {executable}")

    with tempfile.TemporaryDirectory(prefix="xenix-packaged-smoke-") as runtime_home:
        runtime_root = Path(runtime_home)
        environment = os.environ.copy()
        environment["XENIX_APP_HOME"] = str(runtime_root)
        if sys.platform == "darwin":
            # Do not let a developer's environment supply libraries missing from the bundle.
            for key in ("DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "XENIX_KNOWLEDGE_OCR_SMOKE_ARCHIVE"):
                environment.pop(key, None)
            check_ocr = False
        else:
            vector_dir = executable.parent.parent / "knowledge-vector"
            vector_catalog = json.loads((vector_dir / "vector_catalog.json").read_text(encoding="utf-8"))
            archive = vector_dir / vector_catalog["artifact_name"]
            if not archive.is_file() or archive.parent != vector_dir:
                raise RuntimeError("The packaged vector component is missing.")
            environment["XENIX_VECTOR_SMOKE_ARCHIVE"] = str(archive.resolve())
            check_ocr = _prepare_ocr_smoke_inputs(environment)

        print("Packaged smoke: first launch and component activation", flush=True)
        _run_frozen_checks(executable, runtime_root, environment, timeout=args.timeout_seconds)

        _verify_runtime_evidence(runtime_root, check_ocr=check_ocr)

        if args.verify_offline_reuse:
            # A missing explicit source rules out both local reinstall and an
            # accidental download from the production feed on the second run.
            marker_path = runtime_root / "state" / "knowledge-smoke.json"
            marker_path.unlink()
            environment["XENIX_VECTOR_SMOKE_ARCHIVE"] = str(runtime_root / "unavailable.zip")
            environment.pop("XENIX_KNOWLEDGE_OCR_SMOKE_ARCHIVE", None)
            environment.pop("XENIX_KNOWLEDGE_OCR_SMOKE_IMAGE", None)
            print("Packaged smoke: offline vector reuse in a new process", flush=True)
            _run_frozen_checks(executable, runtime_root, environment, timeout=args.timeout_seconds)
            if json.loads(marker_path.read_text()).get("lancedb") is not True:
                raise RuntimeError("Packaged smoke did not query the cached vector engine offline.")

    print(f"Packaged smoke test passed for {executable}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
