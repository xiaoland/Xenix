from __future__ import annotations

from typing import TYPE_CHECKING

from .facts import (
    PreparedDiscoveryCorpus,
    RetrievalMatch,
    SanitizedTermFact,
    TextClusterApplication,
    TextClusterEvaluation,
    TextClusterProfileFact,
    TextClusterSizeFact,
    TextClusteringApplyFacts,
    TextClusteringEvaluationFacts,
    TextClusteringQualityFacts,
    TextClusteringStabilityFacts,
    TextDiscoveryIsolationFacts,
    TextRetrievalApplication,
    TextRetrievalApplyFacts,
    TextRetrievalEvaluation,
    TextRetrievalEvaluationFacts,
    TextRetrievalIndexDiagnosticFacts,
    TextRetrievalRankingFacts,
    TextTopicApplication,
    TextTopicApplyFacts,
    TextTopicEvaluation,
    TextTopicEvaluationFacts,
    TextTopicPrevalenceFact,
    TextTopicProfileFact,
    TextTopicQualityFacts,
    TextTopicSplitFacts,
    TextTopicStabilityFacts,
)

if TYPE_CHECKING:
    from .engines import (
        MultilingualTextClusterer,
        MultilingualTextRetriever,
        MultilingualTopicDiscoverer,
    )
    from .preparation import prepare_discovery_corpus

__all__ = [
    "MultilingualTextClusterer",
    "MultilingualTextRetriever",
    "MultilingualTopicDiscoverer",
    "PreparedDiscoveryCorpus",
    "RetrievalMatch",
    "SanitizedTermFact",
    "TextClusterApplication",
    "TextClusterEvaluation",
    "TextClusterProfileFact",
    "TextClusterSizeFact",
    "TextClusteringApplyFacts",
    "TextClusteringEvaluationFacts",
    "TextClusteringQualityFacts",
    "TextClusteringStabilityFacts",
    "TextDiscoveryIsolationFacts",
    "TextRetrievalApplication",
    "TextRetrievalApplyFacts",
    "TextRetrievalEvaluation",
    "TextRetrievalEvaluationFacts",
    "TextRetrievalIndexDiagnosticFacts",
    "TextRetrievalRankingFacts",
    "TextTopicApplication",
    "TextTopicApplyFacts",
    "TextTopicEvaluation",
    "TextTopicEvaluationFacts",
    "TextTopicPrevalenceFact",
    "TextTopicProfileFact",
    "TextTopicQualityFacts",
    "TextTopicSplitFacts",
    "TextTopicStabilityFacts",
    "prepare_discovery_corpus",
]


def __getattr__(name: str) -> object:
    """Keep reading persisted results independent of the numerical engines."""
    if name == "prepare_discovery_corpus":
        from .preparation import prepare_discovery_corpus

        return prepare_discovery_corpus
    if name in {"MultilingualTextClusterer", "MultilingualTextRetriever", "MultilingualTopicDiscoverer"}:
        from . import engines

        return getattr(engines, name)
    raise AttributeError(name)
