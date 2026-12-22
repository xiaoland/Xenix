from pathlib import Path

import pytest

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.services.knowledge_service import (
    KnowledgeRetrievalUnavailable,
    KnowledgeSemanticCandidates,
    KnowledgeSemanticIntegrityError,
    KnowledgeSemanticUnavailable,
    KnowledgeService,
)
from xenix.services.storage import StorageBootstrapService
from tests.support.knowledge_test_support import seed_knowledge_text


class _SemanticSearch:
    def __init__(self) -> None:
        self.unit_ids: list[int] = []
        self.error: Exception | None = None
        self.calls: list[tuple[str, str, int]] = []

    def is_configured(self) -> bool:
        return True

    def search(
        self,
        query: str,
        *,
        library_id: str,
        limit: int,
    ) -> KnowledgeSemanticCandidates:
        self.calls.append((query, library_id, limit))
        if self.error is not None:
            raise self.error
        return KnowledgeSemanticCandidates(
            unit_ids=tuple(self.unit_ids[:limit]),
            corpus_fingerprint="fake-corpus",
            profile_fingerprint="fake-profile",
            generation_id=101,
        )

    def is_current(
        self,
        _candidates: KnowledgeSemanticCandidates,
        *,
        library_id: str,
    ) -> bool:
        return library_id == "global"


def _service(
    monkeypatch,
    tmp_path: Path,
    *,
    semantic_search=None,
) -> KnowledgeService:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    context = StorageBootstrapService().initialize(paths)
    return KnowledgeService(
        context.session_factory,
        semantic_search=semantic_search,
    )


def test_cjk_keyword_lookup_returns_bounded_source_linked_unit(
    monkeypatch,
    tmp_path: Path,
) -> None:
    service = _service(monkeypatch, tmp_path)
    document = seed_knowledge_text(
        service,
        title="华东雨季备货规则",
        text="8—9 月华东门店仅雨具按 3 周平均销量建立目标库存。\n\n防晒用品沿用常规库存策略。",
    )

    matches = service.lookup("华东雨季雨具备货")

    assert len(matches) == 1
    assert matches[0].document_id == document.id
    assert matches[0].title == "华东雨季备货规则"
    assert "3 周平均销量" in matches[0].quote
    assert matches[0].locator == {"passage": 1}


def test_semantic_mode_recovers_a_lexical_miss(monkeypatch, tmp_path: Path) -> None:
    semantic = _SemanticSearch()
    service = _service(monkeypatch, tmp_path, semantic_search=semantic)
    seed_knowledge_text(
        service,
        title="运营指引",
        text="防水出行品类按照最近三期周均销量设定目标量，并扣减现存数量。",
    )
    unit = service.lookup("防水出行")[0]
    semantic.unit_ids = [unit.unit_id]

    assert service.lookup("雨季商品补货规则") == []
    result = service.retrieve("雨季商品补货规则", mode="semantic")

    assert result.mode == "semantic"
    assert [match.unit_id for match in result.matches] == [unit.unit_id]
    assert semantic.calls == [("雨季商品补货规则", "global", 20)]


def test_auto_falls_back_honestly_but_explicit_semantic_does_not(
    monkeypatch,
    tmp_path: Path,
) -> None:
    semantic = _SemanticSearch()
    semantic.error = KnowledgeSemanticUnavailable()
    service = _service(monkeypatch, tmp_path, semantic_search=semantic)
    seed_knowledge_text(service, title="规则", text="雨具补货使用三周需求。")

    automatic = service.retrieve("雨具补货", mode="auto")

    assert automatic.requested_mode == "auto"
    assert automatic.mode == "keyword"
    assert len(automatic.matches) == 1
    with pytest.raises(KnowledgeRetrievalUnavailable) as error:
        service.retrieve("雨具补货", mode="semantic")
    assert error.value.available_modes == ["keyword"]

    with pytest.raises(KnowledgeRetrievalUnavailable):
        service.retrieve("雨具补货", mode="hybrid")
    semantic.error = KnowledgeSemanticIntegrityError()
    with pytest.raises(KnowledgeSemanticIntegrityError):
        service.retrieve("雨具补货", mode="auto")


def test_empty_semantic_matches_are_not_an_unavailable_index(storage) -> None:
    semantic = _SemanticSearch()
    service = KnowledgeService(storage.session_factory, semantic_search=semantic)
    seed_knowledge_text(service, title="规则", text="雨具补货使用三周需求。")
    assert service.lookup("雨具补货")
    assert not semantic.calls
    result = service.retrieve("雨具补货", mode="semantic")
    assert result.requested_mode == result.mode == "semantic"
    assert result.matches == []


def test_document_scope_is_applied_after_the_global_vector_window(storage) -> None:
    semantic = _SemanticSearch()
    service = KnowledgeService(storage.session_factory, semantic_search=semantic)
    wanted = seed_knowledge_text(service, title="included", text="summer inventory")
    seed_knowledge_text(service, title="other", text="winter forecast")
    first = service.lookup("winter")[0]
    target = service.lookup("summer")[0]
    semantic.unit_ids = [first.unit_id] * 20 + [target.unit_id]
    result = service.retrieve("summer", mode="semantic", document_ids=[wanted.id], top_k=1)
    assert result.matches == []
    hybrid = service.retrieve("summer", mode="hybrid", document_ids=[wanted.id], top_k=1)
    assert [item.unit_id for item in hybrid.matches] == [target.unit_id]
    assert semantic.calls == [("summer", "global", 20)] * 2


def test_hybrid_rank_uses_each_route_once_and_breaks_ties_by_id() -> None:
    candidates = KnowledgeSemanticCandidates((4, 4, 9, 2), "corpus", "profile", 1)
    assert candidates.rank(limit=2) == [4, 9]
    assert candidates.rank(keyword_ids=[3, 9, 1], limit=3) == [9, 3, 4]
