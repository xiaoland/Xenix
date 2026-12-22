from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.support.knowledge_test_support import seed_knowledge_text
from xenix.services import vector_runtime
from xenix.services.embedding_service import EmbeddingBatch, EmbeddingProfile
from xenix.services.job_scheduler import JobScheduler
from xenix.services.knowledge_index_service import KnowledgeIndexService
from xenix.services.knowledge_job_handlers import KnowledgeIndexHandler
from xenix.services.knowledge_semantic_service import KnowledgeSemanticService
from xenix.services.knowledge_service import (
    KnowledgeRetrievalUnavailable,
    KnowledgeSemanticUnavailable,
    KnowledgeService,
)
from xenix.services.knowledge_task_query import KnowledgeTaskQueryService
from xenix.services.knowledge_workspace_service import KnowledgeTaskActions
from xenix.services.knowledge_vector_store import LanceKnowledgeVectorStore
from xenix.services.storage.models import JobDomain
from xenix.services.vector_runtime import VectorRuntimeUnavailable


class _Embeddings:
    profile = EmbeddingProfile("test", "local", 3, "profile-1")
    enabled = True

    def __init__(self):
        self.calls = []

    def freeze(self):
        return self if self.enabled else None

    def embed_texts(self, texts):
        self.calls.append(tuple(texts))
        return EmbeddingBatch(self.profile, tuple((1.0, 0.0, 0.0) for _ in texts))


@pytest.fixture
def services(storage, app_paths):
    embeddings = _Embeddings()
    semantic = KnowledgeSemanticService(
        storage.session_factory,
        embedding_service=embeddings,
        vector_store=LanceKnowledgeVectorStore(app_paths),
    )
    knowledge = KnowledgeService(storage.session_factory, semantic_search=semantic)
    return knowledge, semantic, embeddings


def test_no_vector_download_on_empty_unconfigured_keyword_or_unindexed_reads(services, monkeypatch):
    knowledge, semantic, embeddings = services
    mounts = []

    def unavailable(*, download, **kwargs):
        mounts.append(download)
        raise VectorRuntimeUnavailable()

    monkeypatch.setattr(vector_runtime, "mount_vector_runtime", unavailable)
    with ThreadPoolExecutor() as worker:
        with pytest.raises(KnowledgeSemanticUnavailable):
            worker.submit(semantic.rebuild_generation).result()
        seed_knowledge_text(knowledge, title="guide", text="umbrella restocking rule")
        embeddings.enabled = False
        with pytest.raises(KnowledgeSemanticUnavailable):
            worker.submit(semantic.rebuild_generation).result()
        embeddings.enabled = True
        assert worker.submit(knowledge.retrieve, "umbrella", mode="keyword").result().matches
        assert worker.submit(knowledge.retrieve, "umbrella", mode="auto").result().mode == "keyword"
        assert not worker.submit(semantic.inspect_index).result().ready
    assert not mounts and not embeddings.calls


def test_missing_reader_preserves_index_and_falls_back_before_charging(services, monkeypatch):
    knowledge, semantic, embeddings = services
    doc = seed_knowledge_text(knowledge, title="guide", text="umbrella restocking rule")
    generation = semantic.rebuild_generation()
    embeddings.calls.clear()
    with monkeypatch.context() as missing:
        missing.setitem(sys.modules, "lancedb", None)
        with pytest.raises(VectorRuntimeUnavailable):
            semantic.cleanup_storage()
        assert semantic.inspect_index().runtime_unavailable
        assert knowledge.retrieve("umbrella").mode == "keyword"
        for mode in ("semantic", "hybrid"):
            with pytest.raises(KnowledgeRetrievalUnavailable):
                knowledge.retrieve("umbrella", mode=mode)
    assert not embeddings.calls
    assert semantic.cleanup_storage().healthy_metadata == 1
    assert semantic.inspect_index().generation_id == generation.id
    assert knowledge.retrieve("umbrella", mode="semantic").matches[0].document_id == doc.id


def test_first_compatible_search_downloads_only_off_main_thread_and_rechecks_account(services, monkeypatch):
    knowledge, semantic, embeddings = services
    seed_knowledge_text(knowledge, title="guide", text="umbrella restocking rule")
    semantic.rebuild_generation()
    embeddings.calls.clear()
    downloads = []

    def install(*, download, **kwargs):
        if not download:
            raise VectorRuntimeUnavailable()
        downloads.append(threading.current_thread())
        embeddings.enabled = False

    monkeypatch.setattr(vector_runtime, "mount_vector_runtime", install)
    assert semantic.inspect_index().runtime_unavailable
    assert knowledge.retrieve("umbrella").mode == "keyword"
    assert not downloads
    with ThreadPoolExecutor() as worker:
        assert worker.submit(knowledge.retrieve, "umbrella").result().mode == "keyword"
    assert len(downloads) == 1 and downloads[0] is not threading.main_thread()
    assert not embeddings.calls


def test_switching_accounts_during_download_never_bills_the_replacement_session(
    app_paths, storage, monkeypatch,
):
    from tests.support.consumer_http import loopback, sample
    from xenix.consumer import AccountSession, ConsumerSession
    from xenix.consumer_api import models
    from xenix.consumer_gateway import ConsumerEmbeddingService, ConsumerEmbeddingSettings
    from xenix.services.embedding_service import ManagedEmbeddingError

    with loopback() as backend:
        session = ConsumerSession(backend.url)
        account = models.MeResponse.model_validate(sample("GET /v1/me"))
        session.active = AccountSession(account, "a" * 43)
        semantic = KnowledgeSemanticService(
            storage.session_factory,
            embedding_service=ConsumerEmbeddingService(ConsumerEmbeddingSettings(session)),
            vector_store=LanceKnowledgeVectorStore(app_paths),
        )
        seed_knowledge_text(KnowledgeService(storage.session_factory), title="guide", text="umbrella rule")
        installed = False

        def install(*, download, **kwargs):
            nonlocal installed
            if installed:
                return
            if not download:
                raise VectorRuntimeUnavailable()
            session.active = AccountSession(account, "b" * 43)
            installed = True

        monkeypatch.setattr(vector_runtime, "mount_vector_runtime", install)
        with ThreadPoolExecutor() as worker, pytest.raises(ManagedEmbeddingError) as error:
            worker.submit(semantic.rebuild_generation).result()
        assert installed and error.value.error_code == "session_invalid"
        assert not backend.calls


@pytest.mark.parametrize("cancel_via", ["scheduler", "workspace"])
def test_download_progress_cancel_retry_and_reuse_after_activation(services, storage, monkeypatch, cancel_via):
    knowledge, semantic, embeddings = services
    seed_knowledge_text(knowledge, title="guide", text="umbrella restocking rule")
    generation = semantic.rebuild_generation()
    embeddings.calls.clear()
    scheduler = JobScheduler(storage.session_factory, [])
    indexes = KnowledgeIndexService(
        session_factory=storage.session_factory,
        semantic_service=semantic,
        embedding_service=embeddings,
        embedding_settings_source=SimpleNamespace(load=lambda: SimpleNamespace(batch_size=8)),
        scheduler=scheduler,
    )
    scheduler.register_handler(KnowledgeIndexHandler(indexes))
    tasks = KnowledgeTaskQueryService(storage.session_factory)
    entered, release = threading.Event(), threading.Event()
    attempts = []
    ready = False

    def install(*, download, progress, cancelled):
        nonlocal ready
        if ready:
            return
        if not download:
            raise VectorRuntimeUnavailable()
        attempts.append(download)
        progress(5_000_000, 10_000_000)
        if len(attempts) == 1:
            entered.set()
            assert release.wait(timeout=10)
            assert cancelled()
            # A click racing the last chunk must win even if the downloader returns.
            return
        if len(attempts) == 2:
            raise VectorRuntimeUnavailable("local path or request details")
        ready = True

    monkeypatch.setattr(vector_runtime, "mount_vector_runtime", install)
    scheduler.start()
    try:
        assert indexes.status().text_vector_state == "needs_attention"
        assert not indexes.needs_vector_rebuild(embeddings.profile)
        task_id = indexes.enqueue_rebuild(["text_vector"], trigger="manual")
        assert entered.wait(timeout=10)
        (task,) = tasks.list_tasks()
        assert task.can_cancel and "50%" in task.target and "10.0 MB" in task.target
        assert scheduler.capabilities(JobDomain.KNOWLEDGE, task_id).can_cancel
        if cancel_via == "workspace":
            KnowledgeTaskActions(Mock(), Mock(), indexes).cancel(task)
        else:
            scheduler.request_cancel(JobDomain.KNOWLEDGE, task_id)
        release.set()
        assert scheduler.wait_idle(10)
        (task,) = tasks.list_tasks()
        assert task.status == "cancelled" and task.can_retry and not task.can_cancel
        indexes.enqueue_rebuild(task.index_kinds, trigger="manual")
        assert scheduler.wait_idle(10)
        failed = tasks.list_tasks()[0]
        assert failed.can_retry and failed.error_code == "knowledge_vector_runtime_unavailable"
        assert "local path" not in failed.error_summary
        indexes.enqueue_rebuild(failed.index_kinds, trigger="manual")
        assert scheduler.wait_idle(10)
        assert tasks.list_tasks()[0].status == "succeeded"
        assert semantic.inspect_index().generation_id == generation.id
        assert len(attempts) == 3 and not embeddings.calls
    finally:
        release.set()
        scheduler.shutdown()
        indexes.shutdown()
