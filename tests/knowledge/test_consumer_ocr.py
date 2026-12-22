"""Exercise local OCR admission, activation, replay and publication without Paddle or a network."""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
import pytest
from sqlmodel import select

from xenix.exceptions import ValidationError
from xenix.services.artifact_service import ArtifactService
from xenix.services.job_scheduler import JobScheduler
from xenix.services.job_service import JobDomain, JobQueryService, JobStatus
from xenix.services.knowledge_derivation_service import KnowledgeDerivationService
from xenix.services.knowledge_import_service import ImportExecution, KnowledgeImportService
from xenix.services.knowledge_import_worker import (
    InlineKnowledgeImportWorkerRunner, LocalKnowledgeImportWorkerRunner, knowledge_import_worker_entry,
)
from xenix.services.knowledge_job_handlers import KnowledgeDerivationHandler, KnowledgeImportHandler
from xenix.services.knowledge_packaged_smoke import _write_simple_pdf
from xenix.services.knowledge_service import KnowledgeService
from xenix.services.paddle_ocr import (
    LocalPaddleOcrBundleSource, PaddleOcrBundleCatalog, PaddleOcrDeploymentService, PaddleOcrService, PaddleOcrState,
)
from xenix.services.paddle_ocr.bundle import generation_id
from xenix.services.storage.models import KnowledgeCanonicalGenerationRow
from xenix.services.storage.repositories import KnowledgeRepository


# Only substitute the executable. The deployment, wire protocol, final Windows
# path, worker result, canonical publication and retrieval are production code.
_WORKER = b"""
import json, struct, sys
src, out = sys.stdin.buffer, sys.stdout.buffer
while prefix := src.read(4):
    req = json.loads(src.read(struct.unpack(">I", prefix)[0]))
    op = req["operation"]
    result = {
        "version": {"protocol_version": 2, "runtime_id": "synthetic"},
        "initialize": {"initialized": True},
        "self_test": {"success": True},
        "recognize": {"regions": [{"text": "Synthetic invoice quantity forty", "confidence": 1,
                                   "polygon": [[1,1],[30,1],[30,10],[1,10]]}]},
        "shutdown": {},
    }[op]
    body = json.dumps(dict(protocol_version=2, request_id=req["request_id"], ok=True, result=result)).encode()
    out.write(struct.pack(">I",len(body)) + body)
    out.flush()
    if op == "shutdown":
        break
"""


@contextmanager
def _synthetic_process():
    start = subprocess.Popen

    def launch(args, *positional, **kwargs):
        if isinstance(args, list) and str(args[0]).endswith("synthetic.py"):
            args = [sys.executable, "-I", *args]
        return start(args, *positional, **kwargs)

    with patch.object(subprocess, "Popen", launch):
        yield


def _child_entry(request, event_queue):
    with _synthetic_process():
        knowledge_import_worker_entry(request, event_queue)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    members = {"synthetic.py": _WORKER, "det/weights": b"detection", "rec/weights": b"recognition"}
    manifest = {
        "schema_version": 1, "protocol_version": 2, "runtime_id": "synthetic", "model_pack_id": "tiny",
        "engine": "paddle-inference", "engine_version": "test", "architecture": "windows-x86_64",
        "executable": "synthetic.py", "models": {"detection": "det", "recognition": "rec"},
        "files": [{"path": name, "bytes": len(data), "sha256": sha256(data).hexdigest()}
                  for name, data in members.items()],
    }
    archive = tmp_path / "tiny.zip"
    with ZipFile(archive, "w") as package:
        for name, data in members.items():
            package.writestr("bundle/" + name, data)
        package.writestr("bundle/runtime.json", json.dumps(manifest))
    catalog = {
        "schema_version": 1, "protocol_version": 2, "runtime_id": "synthetic", "model_pack_id": "tiny",
        "artifact_name": archive.name, "artifact_bytes": archive.stat().st_size,
        "artifact_sha256": sha256(archive.read_bytes()).hexdigest(),
    }
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setenv("XENIX_KNOWLEDGE_OCR_CATALOG", str(path))
    monkeypatch.setenv("XENIX_KNOWLEDGE_OCR_ARTIFACT", str(archive))
    with _synthetic_process():
        yield LocalPaddleOcrBundleSource(PaddleOcrBundleCatalog.from_payload(catalog), archive)


def _scan(tmp_path: Path, number: int) -> Path:
    path = tmp_path / f"scan-{number}.png"
    Image.new("RGB", (80 + number, 32), "white").save(path)
    return path


@contextmanager
def _runtime(paths, storage, *, spawned=False, automatic=True):
    sessions = storage.session_factory
    scheduler = JobScheduler(sessions, [])
    deployment = PaddleOcrDeploymentService(paths, automatic=automatic)
    derivation = KnowledgeDerivationService(paths=paths, session_factory=sessions, scheduler=scheduler)
    imports = KnowledgeImportService(
        paths=paths, session_factory=sessions, artifact_service=ArtifactService(sessions),
        knowledge_repository=KnowledgeRepository(),
        canonical_ready_notifier=derivation.enqueue_generation,
        execution=ImportExecution(
            scheduler=scheduler,
            worker_runner=LocalKnowledgeImportWorkerRunner(entrypoint=_child_entry) if spawned else InlineKnowledgeImportWorkerRunner(paths, ocr_service=PaddleOcrService(deployment)),
            automatic_ocr=deployment if automatic else None,
        ),
    )
    scheduler.register_handler(KnowledgeImportHandler(imports))
    scheduler.register_handler(KnowledgeDerivationHandler(derivation))
    try:
        scheduler.start()
        yield scheduler, imports, deployment
    finally:
        scheduler.shutdown()
        imports.shutdown()
        derivation.shutdown()


def _preparations(storage):
    return [j for j in JobQueryService(storage.session_factory).list_jobs() if j.kind == "ocr_preparation"]


@pytest.mark.slow
def test_shared_preparation_yields_slot_and_resumes_spawned_imports(app_paths, storage, tmp_path, bundle, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    copy = LocalPaddleOcrBundleSource.materialize

    def blocked(source, destination, *, checkpoint):
        entered.set()
        assert release.wait(60)
        copy(source, destination, checkpoint=checkpoint)

    monkeypatch.setattr(LocalPaddleOcrBundleSource, "materialize", blocked)
    with _runtime(app_paths, storage, spawned=True) as (scheduler, imports, deployment):
        try:
            first = imports.enqueue_file(_scan(tmp_path, 1))
            assert entered.wait(30)
            second = imports.enqueue_file(_scan(tmp_path, 2))
            text = tmp_path / "native.pdf"
            _write_simple_pdf(text, "This native document can be imported while OCR is being prepared.")
            assert imports.import_file(text, timeout=45).canonical_ready
            assert not scheduler.wait_idle(0)
            assert {item.import_id for item in imports.list_imports() if item.phase == "waiting_for_ocr"} == {
                first.import_id, second.import_id,
            }
            preparation, = _preparations(storage)
            assert preparation.phase == "downloading_bundle" and preparation.active
        finally:
            release.set()
        assert scheduler.wait_idle(60)
        assert deployment.open_runtime().generation_id == generation_id(bundle.catalog)
        preparation, = _preparations(storage)
        assert preparation.status is JobStatus.SUCCEEDED
        with storage.session_factory() as session:
            rows = session.exec(select(KnowledgeCanonicalGenerationRow)).all()
            scans = [row.pipeline_payload["ocr"] for row in rows if row.source_format == "png"]
        assert len(scans) == 2
        assert all(p["runtime"]["generation_id"] == generation_id(bundle.catalog) for p in scans)
        assert any("forty" in hit.quote for hit in KnowledgeService(storage.session_factory).lookup("invoice"))


@pytest.mark.parametrize("failure", ["offline", "integrity", "cancel"])
def test_preparation_failure_retains_inputs_and_retry_recovers(
    app_paths, storage, tmp_path, bundle, monkeypatch, failure,
):
    entered, release = threading.Event(), threading.Event()
    copy = LocalPaddleOcrBundleSource.materialize

    def fail(source, destination, *, checkpoint):
        if failure == "offline":
            raise ValidationError("network details must not reach jobs", error_code="knowledge_ocr_download_failed")
        destination.write_bytes(b"incomplete")
        if failure == "cancel":
            entered.set()
            assert release.wait(15)
            checkpoint()

    monkeypatch.setattr(LocalPaddleOcrBundleSource, "materialize", fail)
    source = _scan(tmp_path, 3)
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        receipt = imports.enqueue_file(source)
        if failure == "cancel":
            try:
                assert entered.wait(15)
                job, = _preparations(storage)
                assert scheduler.request_cancel(job.domain, job.raw_reference)
            finally:
                release.set()
        assert scheduler.wait_idle(15)
        job, = _preparations(storage)
        assert job.status is (JobStatus.CANCELLED if failure == "cancel" else JobStatus.FAILED)
        expected = {"cancel": "knowledge_ocr_cancelled", "integrity": "knowledge_ocr_bundle_integrity_failed",
                    "offline": "knowledge_ocr_download_failed"}[failure]
        assert job.error_code == expected and "network details" not in job.error_summary
        item, = imports.list_imports()
        assert item.retryable and item.error_code == expected and item.document_id is None
        assert not (app_paths.cache / "knowledge-ocr/active.json").exists()
        assert not list((app_paths.cache / "knowledge-ocr/downloads").glob("*.part"))
        source.unlink()
        monkeypatch.setattr(LocalPaddleOcrBundleSource, "materialize", copy)
        retry_id = receipt.import_id if failure == "offline" else job.raw_reference
        assert scheduler.request_retry(JobDomain.KNOWLEDGE, retry_id)
        assert scheduler.wait_idle(30)
        assert not scheduler.request_retry(JobDomain.KNOWLEDGE, retry_id)
        assert deployment.status_snapshot().state is PaddleOcrState.READY
        assert len([i for i in imports.list_imports() if i.status == "canonical_ready"]) == 1


def test_restart_replays_interruption_and_refreshes_stale_verification_offline(
    app_paths, storage, tmp_path, bundle, monkeypatch,
):
    entered, release = threading.Event(), threading.Event()
    copy = LocalPaddleOcrBundleSource.materialize

    def interrupted(source, destination, *, checkpoint):
        entered.set()
        while not release.wait(0.02):
            checkpoint()

    monkeypatch.setattr(LocalPaddleOcrBundleSource, "materialize", interrupted)
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        original = _scan(tmp_path, 4)
        first = imports.enqueue_file(original)
        assert entered.wait(15)
        original.unlink()
        job, = _preparations(storage)
    monkeypatch.setattr(LocalPaddleOcrBundleSource, "materialize", copy)
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        assert scheduler.wait_idle(30)
        assert imports.wait_for_import(first.import_id, timeout=2).canonical_ready
        recovered, = _preparations(storage)
        assert recovered.reference == job.reference and recovered.status is JobStatus.SUCCEEDED
        bundle.artifact_path.unlink()
        cache = app_paths.cache / "knowledge-ocr"
        (cache / "downloads" / bundle.catalog.artifact_name).unlink()
        assert imports.import_file(_scan(tmp_path, 5), timeout=15).canonical_ready
        assert len(_preparations(storage)) == 1
        (cache / "verification.json").unlink()
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        assert scheduler.wait_idle(15)
        assert deployment.status_snapshot().state is PaddleOcrState.READY
        assert imports.import_file(_scan(tmp_path, 6), timeout=15).canonical_ready
        assert len(_preparations(storage)) == 2


@pytest.mark.parametrize("during_handoff", [False, True])
def test_cancel_one_waiter_preserves_the_other_and_retries_from_cas(
    app_paths, storage, tmp_path, bundle, monkeypatch, during_handoff,
):
    entered, release = threading.Event(), threading.Event()
    copy = LocalPaddleOcrBundleSource.materialize

    def blocked(source, destination, *, checkpoint):
        entered.set()
        assert release.wait(30)
        copy(source, destination, checkpoint=checkpoint)

    monkeypatch.setattr(LocalPaddleOcrBundleSource, "materialize", blocked)
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        yielding, resume = threading.Event(), threading.Event()
        if during_handoff:
            suspend = scheduler._suspend

            def pause_before_registration(domain, reference, dependency):
                yielding.set()
                assert resume.wait(15)
                suspend(domain, reference, dependency)

            monkeypatch.setattr(scheduler, "_suspend", pause_before_registration)
        try:
            source = _scan(tmp_path, 11)
            first = imports.enqueue_file(source)
            if during_handoff:
                assert yielding.wait(15)
                assert imports.cancel_import(first.import_id)
                resume.set()
            assert entered.wait(15)
            source.unlink()
            second = imports.enqueue_file(_scan(tmp_path, 12))
            if not during_handoff:
                assert imports.cancel_import(first.import_id)
            text = tmp_path / "receipt.txt"
            text.write_text("Ordinary receipts are still searchable.", encoding="utf-8")
            assert imports.import_file(text, timeout=15).canonical_ready
            assert imports.job_outcome(first.import_id)[0] == "cancelled"
            assert scheduler.request_retry(JobDomain.KNOWLEDGE, first.import_id)
        finally:
            resume.set()
            release.set()
        assert scheduler.wait_idle(30)
        assert imports.wait_for_import(second.import_id, timeout=2).canonical_ready
        assert len(_preparations(storage)) == 1
        assert len([i for i in imports.list_imports() if i.status == "canonical_ready"]) == 3


def test_manual_edition_keeps_unavailable_projection_and_never_installs(app_paths, storage, tmp_path, bundle):
    with _runtime(app_paths, storage, automatic=False) as (scheduler, imports, deployment):
        result = imports.import_file(_scan(tmp_path, 7), timeout=15)
        assert result.canonical_ready and scheduler.wait_idle(15)
        assert deployment.status_snapshot().state is PaddleOcrState.NOT_INSTALLED
        assert not _preparations(storage)
        with storage.session_factory() as session:
            generation = session.get(KnowledgeCanonicalGenerationRow, result.canonical_generation_id)
            assert generation.pipeline_payload["ocr"]["status"] == "unavailable"


def test_failed_replacement_cannot_activate_or_reuse_a_different_catalog(
    app_paths, storage, tmp_path, bundle, monkeypatch,
):
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        assert imports.import_file(_scan(tmp_path, 13), timeout=15).canonical_ready
        assert scheduler.wait_idle(15)
        installed = deployment.open_runtime()
        active = app_paths.cache / "knowledge-ocr/active.json"
        pointer = active.read_bytes()

    # Same model/runtime names, different archive. Its own digest is valid,
    # but its recognition weights do not match the internal member manifest.
    path = tmp_path / "catalog.json"
    catalog = json.loads(path.read_bytes())
    replacement = tmp_path / "replacement.zip"
    with ZipFile(bundle.artifact_path) as old, ZipFile(replacement, "w") as new:
        for name in old.namelist():
            new.writestr(name, b"modified" if name.endswith("rec/weights") else old.read(name))
    catalog.update(artifact_name=replacement.name, artifact_bytes=replacement.stat().st_size,
                   artifact_sha256=sha256(replacement.read_bytes()).hexdigest())
    path.write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setenv("XENIX_KNOWLEDGE_OCR_ARTIFACT", str(replacement))
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        assert deployment.status_snapshot().state is PaddleOcrState.REPAIR_REQUIRED
        imports.enqueue_file(_scan(tmp_path, 14))
        assert scheduler.wait_idle(15)
        assert _preparations(storage)[0].error_code == "knowledge_ocr_bundle_integrity_failed"
        assert active.read_bytes() == pointer
        assert installed.recognition_model_path.joinpath("weights").read_bytes() == b"recognition"


def test_startup_integrity_failure_is_repairable_from_verified_cache(app_paths, storage, tmp_path, bundle):
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        assert imports.import_file(_scan(tmp_path, 15), timeout=15).canonical_ready
        assert scheduler.wait_idle(15)
        runtime = deployment.open_runtime()
    bundle.artifact_path.unlink()
    runtime.recognition_model_path.joinpath("weights").write_bytes(b"damaged")
    (app_paths.cache / "knowledge-ocr/verification.json").unlink()
    with _runtime(app_paths, storage) as (scheduler, imports, deployment):
        assert scheduler.wait_idle(15)
        check = _preparations(storage)[0]
        assert check.status is JobStatus.FAILED
        assert deployment.status_snapshot().state is PaddleOcrState.REPAIR_REQUIRED
        assert scheduler.request_retry(check.domain, check.raw_reference)
        assert scheduler.wait_idle(15)
        assert not scheduler.request_retry(check.domain, check.raw_reference)
        assert deployment.open_runtime().recognition_model_path.joinpath("weights").read_bytes() == b"recognition"
        # A fresh receipt can outlive a working executable. A failed session
        # start must trigger one repair and never publish an empty scan.
        runtime.executable_path.write_bytes(b"raise SystemExit(1)")
        assert imports.import_file(_scan(tmp_path, 16), timeout=20).canonical_ready
        assert scheduler.wait_idle(15)
        assert runtime.executable_path.read_bytes() == _WORKER
        assert _preparations(storage)[0].status is JobStatus.SUCCEEDED
