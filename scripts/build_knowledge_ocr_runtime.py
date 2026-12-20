
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError as PydanticValidationError

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.knowledge_ocr_artifact import (  # noqa: E402
    BuildProvenance,
    KnowledgeOcrRuntimeCatalog,
    stage_runtime,
    verify_consumer_archive,
    write_catalog,
    write_content_addressed_archive,
)
from scripts.knowledge_ocr_inputs import (  # noqa: E402
    LOCK_PATH,
    NATIVE_ROOT,
    ROOT,
    download_locked,
    load_lock,
    sha256_file,
)
from scripts.knowledge_ocr_native import (  # noqa: E402
    NativeRuntimeBuild,
    build_worker,
    extract_inputs,
    prepare_source,
    remove_tree,
    resolve_vcomp,
)


DEFAULT_WORK_ROOT = ROOT / "build" / "knowledge-ocr"
DEFAULT_OUTPUT_ROOT = ROOT / "dist" / "knowledge-ocr"

def verify_output(args: argparse.Namespace) -> tuple[Path, Path]:
    lock = load_lock()
    output = args.output_dir.resolve()
    cache = args.cache_dir.resolve()
    catalog = output / "runtime_catalog.json"
    if not catalog.is_file():
        raise RuntimeError("Cached Knowledge OCR runtime catalog is missing.")
    try:
        payload = KnowledgeOcrRuntimeCatalog.model_validate_json(
            catalog.read_text(encoding="utf-8")
        )
    except (OSError, PydanticValidationError) as exc:
        raise RuntimeError("Cached Knowledge OCR runtime catalog is invalid.") from exc
    if (
        payload.protocol_version != lock.protocol_version
        or payload.runtime_id != lock.runtime_id
        or payload.model_pack_id != lock.model_pack_id
    ):
        raise RuntimeError("Cached Knowledge OCR runtime identity is invalid.")
    archive = output / payload.artifact_name
    if (
        not archive.is_file()
        or archive.stat().st_size != payload.artifact_bytes
        or sha256_file(archive) != payload.artifact_sha256
    ):
        raise RuntimeError("Cached Knowledge OCR runtime artifact is corrupt.")

    golden = download_locked("golden_image", lock.downloads["golden_image"], cache)
    verification = args.work_dir.resolve() / "cached-output-verification"
    verify_consumer_archive(archive, golden, verification, lock)
    return archive, catalog


def _new_build_workspace(work: Path) -> tuple[Path, str]:
    build_nonce = uuid4().hex
    workspace = work / f"build-{build_nonce}"
    workspace.mkdir()
    return workspace, build_nonce


def build(args: argparse.Namespace) -> tuple[Path, Path]:
    lock = load_lock()
    work = args.work_dir.resolve()
    output = args.output_dir.resolve()
    cache = args.cache_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    downloads = {
        name: download_locked(name, item, cache)
        for name, item in lock.downloads.items()
    }
    workspace, build_nonce = _new_build_workspace(work)
    source = prepare_source(lock, workspace / "PaddleOCR")
    inputs = extract_inputs(downloads, workspace, source)
    worker = build_worker(lock, work=workspace, source=source, inputs=inputs)
    vcomp = resolve_vcomp(args.vcomp140, lock.toolchain)
    native = NativeRuntimeBuild(workspace, source, inputs, worker, vcomp)
    runtime = stage_runtime(lock, native, NATIVE_ROOT / "THIRD_PARTY_NOTICES.txt")
    archive = write_content_addressed_archive(
        runtime,
        output,
        runtime_id=lock.runtime_id,
    )
    remove_tree(source)
    verify_consumer_archive(
        archive,
        downloads["golden_image"],
        work / f"consumer-verification-{build_nonce}",
        lock,
        provenance=BuildProvenance(source, build_nonce),
    )
    catalog = output / "runtime_catalog.json"
    write_catalog(lock, archive, catalog)
    return archive, catalog


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the pinned Xenix native OCR runtime")
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_ROOT)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_WORK_ROOT / "downloads")
    parser.add_argument("--vcomp140", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--verify-output",
        action="store_true",
        help="Verify a cached output archive, including its native OCR self-test.",
    )
    mode.add_argument(
        "--check-lock",
        action="store_true",
        help="Validate the pinned lock without downloading or building the runtime.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.check_lock:
        load_lock()
        print(f"Knowledge OCR lock is valid: {LOCK_PATH}")
        return 0
    archive, catalog = verify_output(args) if args.verify_output else build(args)
    print(archive)
    print(catalog)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
