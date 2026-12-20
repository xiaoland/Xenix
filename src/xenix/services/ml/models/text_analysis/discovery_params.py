"""Parameter schemas shared by the multilingual discovery registry entries."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, Field, PositiveInt, field_validator


class _TextDiscoveryParams(Protocol):
    @property
    def preparation_profile(self) -> str: ...

    @property
    def phrase_mode(self) -> str: ...

    @property
    def custom_dictionary_dataset_ids(self) -> list[int]: ...

    @property
    def stopword_dataset_ids(self) -> list[int]: ...


class _MultilingualDiscoveryParamsBase(BaseModel):
    preparation_profile: Literal["multilingual_business_v1"] = "multilingual_business_v1"
    phrase_mode: Literal["unigram", "unigram_bigram"] = "unigram"
    max_features: int = Field(default=5000, ge=200, le=50000)
    custom_dictionary_dataset_ids: list[PositiveInt] = Field(default_factory=list, max_length=4)
    stopword_dataset_ids: list[PositiveInt] = Field(default_factory=list, max_length=4)

    @field_validator("custom_dictionary_dataset_ids", "stopword_dataset_ids")
    @classmethod
    def _resource_ids_are_unique(cls, values: list[int]) -> list[int]:
        if len(values) != len(set(values)):
            raise ValueError("Text preparation Dataset IDs cannot contain duplicates.")
        return values


class MultilingualTextClusteringParams(_MultilingualDiscoveryParamsBase):
    n_clusters: int = Field(default=4, ge=2, le=20)
    displayed_term_count: int = Field(default=8, ge=3, le=12)


class MultilingualTextTopicModelingParams(_MultilingualDiscoveryParamsBase):
    topic_count: int = Field(default=4, ge=2, le=20)
    displayed_term_count: int = Field(default=8, ge=3, le=12)


class MultilingualTextRetrievalParams(_MultilingualDiscoveryParamsBase):
    top_k: int = Field(default=5, ge=1, le=50)
    minimum_similarity: float = Field(default=0.1, ge=0.0, le=1.0)
