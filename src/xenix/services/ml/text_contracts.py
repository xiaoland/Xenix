"""文本预处理与分类证据。训练、推理和读取历史任务沿用同一份词典身份和策略版本。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..data_tokenization_contracts import TextProcessingOptions


_MULTILINGUAL_PROFILE: Literal["multilingual_business_v1"] = "multilingual_business_v1"
_NORMALIZATION_POLICY: Literal["unicode_nfkc_casefold_mask_entities.v1"] = (
    "unicode_nfkc_casefold_mask_entities.v1"
)
_TOKENIZER_POLICY: Literal["jieba_multilingual_business.v1"] = "jieba_multilingual_business.v1"
_GROUP_POLICY: Literal["business_template_connected_union.v1"] = "business_template_connected_union.v1"
_TEMPLATE_POLICY: Literal["masked_token_jaccard.v1"] = "masked_token_jaccard.v1"
_MAX_RESOURCE_TERMS = 20_000


class _StrictFact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class TextResourceReference(_StrictFact):
    dataset_id: int = Field(ge=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    term_count: int = Field(ge=0, le=_MAX_RESOURCE_TERMS)


class TextPreparationSpecification(_StrictFact, TextProcessingOptions):
    profile_key: Literal["multilingual_business_v1"] = _MULTILINGUAL_PROFILE
    normalization_policy_key: Literal["unicode_nfkc_casefold_mask_entities.v1"] = _NORMALIZATION_POLICY
    tokenizer_policy_key: Literal["jieba_multilingual_business.v1"] = _TOKENIZER_POLICY
    phrase_mode: Literal["unigram", "unigram_bigram"]
    ngram_max: int = Field(ge=1, le=2)
    custom_dictionary_references: list[TextResourceReference] = Field(default_factory=list, max_length=4)
    stopword_references: list[TextResourceReference] = Field(default_factory=list, max_length=4)
    resource_identity_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    specification_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class TextPreparationQualityFacts(_StrictFact):
    specification_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_row_count: int = Field(ge=0)
    eligible_row_count: int = Field(ge=0)
    missing_text_row_count: int = Field(ge=0)
    non_empty_text_row_count: int = Field(ge=0)
    empty_after_preparation_row_count: int = Field(ge=0)
    cjk_text_row_count: int = Field(ge=0)
    latin_text_row_count: int = Field(ge=0)
    mixed_script_text_row_count: int = Field(ge=0)
    token_count: int = Field(ge=0)
    custom_dictionary_term_count: int = Field(ge=0, le=_MAX_RESOURCE_TERMS)
    stopword_term_count: int = Field(ge=0, le=_MAX_RESOURCE_TERMS)
    custom_term_match_count: int = Field(ge=0)
    collapsed_exact_duplicate_row_count: int = Field(ge=0)
    collapsed_template_duplicate_row_count: int = Field(ge=0)
    prepared_text_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class TextLeakageFacts(_StrictFact):
    group_policy_key: Literal["business_template_connected_union.v1"] = _GROUP_POLICY
    template_policy_key: Literal["masked_token_jaccard.v1"] = _TEMPLATE_POLICY
    template_similarity_threshold: float = Field(ge=0.0, le=1.0)
    business_group_supplied: bool
    eligible_row_count: int = Field(ge=0)
    business_group_count: int = Field(ge=0)
    template_group_count: int = Field(ge=0)
    connected_group_count: int = Field(ge=0)
    near_duplicate_edge_count: int = Field(ge=0)
    train_business_group_overlap_count: int = Field(ge=0)
    train_template_group_overlap_count: int = Field(ge=0)
    train_connected_group_overlap_count: int = Field(ge=0)
    group_assignment_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class TextVectorizationFacts(_StrictFact):
    fit_row_count: int = Field(ge=0)
    transformed_feature_count: int = Field(ge=0)
    vocabulary_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    inspected_row_count: int = Field(ge=0)
    empty_after_preparation_row_count: int = Field(ge=0)
    out_of_vocabulary_row_count: int = Field(ge=0)


class TextClassificationEvaluationFacts(_StrictFact):
    specification: TextPreparationSpecification
    preparation: TextPreparationQualityFacts
    leakage: TextLeakageFacts
    vectorization: TextVectorizationFacts
    prediction_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class TextClassificationApplyFacts(_StrictFact):
    feature_coverage: dict[str, Any] = Field(default_factory=dict)
    specification: TextPreparationSpecification
    preparation: TextPreparationQualityFacts
    vectorization: TextVectorizationFacts
    prediction_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
