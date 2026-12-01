from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlmodel import select

from tests.support.knowledge_test_support import seed_knowledge_text
from xenix.services.embedding_service import EmbeddingBatch, EmbeddingProfile
from xenix.services.knowledge_index_service import KnowledgeIndexService
from xenix.services.knowledge_semantic_service import KnowledgeSemanticService
from xenix.services.knowledge_service import KnowledgeSemanticUnavailable, KnowledgeService
from xenix.services.knowledge_vector_store import LanceKnowledgeVectorStore
from xenix.services.storage.layout import knowledge_indexes_root
from xenix.services.storage.models import KnowledgeVectorGenerationRow


class _BlockingEmbedding:
    profile = EmbeddingProfile("test", "local", 2, "a" * 64)

    def __init__(self):
        self.block_text = None
        self.entered = Event()
        self.release = Event()

    def freeze(self):
        return self

    def embed_texts(self, texts):
        if self.block_text in texts and not self.entered.is_set():
            self.entered.set()
            assert self.release.wait(timeout=30)
        return EmbeddingBatch(self.profile, tuple((0.6, 0.8) for _ in texts))


@pytest.fixture
def corpus(app_paths, storage):
    embedding = _BlockingEmbedding()
    semantic = KnowledgeSemanticService(
        storage.session_factory,
        embedding_service=embedding,
        vector_store=LanceKnowledgeVectorStore(app_paths),
    )
    knowledge = KnowledgeService(storage.session_factory)
    seed_knowledge_text(knowledge, title="Initial", text="Initial content")
    return embedding, semantic, knowledge


def test_embedding_settings_check_the_proposed_space_and_current_corpus_offline(
    storage, corpus, monkeypatch,
):
    embedding, semantic, knowledge = corpus
    semantic.rebuild_generation()
    monkeypatch.setattr(embedding, "freeze", Mock(side_effect=AssertionError("No active embedding provider")))
    indexes = KnowledgeIndexService(
        session_factory=storage.session_factory, semantic_service=semantic,
        embedding_service=embedding, embedding_settings_source=Mock(), scheduler=Mock(),
    )
    try:
        assert not indexes.needs_vector_rebuild(embedding.profile)
        new_profile = EmbeddingProfile("test", "new-model", 2, "b" * 64)
        assert indexes.needs_vector_rebuild(new_profile)
        assert not indexes.needs_vector_rebuild(new_profile, library_id="empty")
        seed_knowledge_text(knowledge, title="Added while disabled", text="More content")
        assert indexes.needs_vector_rebuild(embedding.profile)
        embedding.freeze.assert_not_called()
    finally:
        indexes.shutdown()


@pytest.mark.parametrize("changed", ["corpus", "profile"])
def test_search_reads_published_generation_while_embedding_and_stale_build_is_discarded(
    app_paths,
    storage,
    corpus,
    changed,
    monkeypatch,
):
    embedding, semantic, knowledge = corpus
    original = semantic.rebuild_generation()
    embedding.block_text = "Initial content"
    with ThreadPoolExecutor(max_workers=2) as workers:
        rebuilding = workers.submit(semantic.rebuild_generation)
        try:
            assert embedding.entered.wait(timeout=10)
            query = workers.submit(semantic.search, "query", library_id="global", limit=1)
            result = query.result(timeout=10)
            assert result.generation_id == original.id
            assert len(result.unit_ids) == 1
            if changed == "corpus":
                seed_knowledge_text(knowledge, title="Later", text="Added during the rebuild")
            else:
                replacement = EmbeddingProfile("test", "new-model", 2, "b" * 64)
                monkeypatch.setattr(embedding, "freeze", lambda: SimpleNamespace(profile=replacement))
        finally:
            embedding.release.set()
        with pytest.raises(KnowledgeSemanticUnavailable):
            rebuilding.result(timeout=10)

    with storage.session_factory() as session:
        assert session.exec(select(KnowledgeVectorGenerationRow.id)).all() == [original.id]
    assert {p.name for p in knowledge_indexes_root(app_paths).iterdir() if p.name.isdigit()} == {str(original.id)}
    assert not semantic.inspect_index().ready


def test_concurrent_automatic_rebuilds_reuse_one_published_generation(storage, corpus):
    embedding, semantic, _knowledge = corpus
    embedding.block_text = "Initial content"
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(semantic.rebuild_generation, force=False)
        try:
            assert embedding.entered.wait(timeout=10)
            second = workers.submit(semantic.rebuild_generation, force=False)
            winner = second.result(timeout=10)
        finally:
            embedding.release.set()
        assert first.result(timeout=10).id == winner.id
    with storage.session_factory() as session:
        assert session.exec(select(KnowledgeVectorGenerationRow.id)).all() == [winner.id]
