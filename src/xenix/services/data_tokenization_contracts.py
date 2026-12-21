from __future__ import annotations

from typing import Annotated, Literal, NotRequired, Self, TypedDict

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator


ColumnIndex = Annotated[int, Field(strict=True, ge=0)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
TokenizerProfile = Literal["zh_business_v1", "multilingual_business_v1"]
PhraseMode = Literal["unigram", "unigram_bigram"]
TokenOutput = Literal["token_text", "token_rows"]
TOKEN_ROW_FIELDS = ("source_row_number", "token_index", "token")
TOKEN_OUTPUT_DESCRIPTION = (
    "token_text writes space-separated words and counts to token_text and token_count, replacing those output "
    "columns if present. token_rows emits one row per word. Identifier columns cannot use its generated names "
    + ", ".join(TOKEN_ROW_FIELDS) + "."
)


def _check_resource_ids(dictionary_ids: list[int], stopword_ids: list[int]) -> None:
    if len(dictionary_ids) != len(set(dictionary_ids)) or len(stopword_ids) != len(set(stopword_ids)):
        raise ValueError("Text preparation resource Dataset IDs cannot contain duplicates.")
    if set(dictionary_ids) & set(stopword_ids):
        raise ValueError("A text resource Dataset cannot be both a custom dictionary and a stopword list.")


class TextResourceSelection(BaseModel):
    """Ordered, disjoint references. Resolve files only once the owning project is known."""

    custom_dictionary_dataset_ids: list[PositiveInt] = Field(
        default_factory=list, max_length=4, description="One-column custom term Datasets.",
    )
    stopword_dataset_ids: list[PositiveInt] = Field(
        default_factory=list, max_length=4, description="One-column stopword Datasets.",
    )

    @model_validator(mode="after")
    def _distinct_resources(self) -> Self:
        _check_resource_ids(self.custom_dictionary_dataset_ids, self.stopword_dataset_ids)
        return self


class StagedTextResourceInput(BaseModel):
    """A registered Dataset staged to a worker-local, integrity-checked file."""

    model_config = ConfigDict(extra="forbid", strict=True)

    dataset_id: int = Field(ge=1)
    absolute_path: str = Field(min_length=1)
    source_sha256: Sha256


class TextProcessingOptions(BaseModel):
    """Portable choices retained with an analyzer, independent of resource staging."""

    text_strategy: Literal["words", "characters", "pretokenized"] = Field(
        default="words", description="Words use multilingual segmentation; characters use character n-grams; pretokenized uses whitespace-separated tokens without re-segmenting."
    )
    stopword_policy: Literal["none", "business"] = Field(
        default="business", description="Words/pretokenized only: none keeps words; business applies built-in stopwords. Explicit stopword datasets additionally filter tokens."
    )
    minimum_token_length: int = Field(default=2, ge=1, le=20, description="Words/pretokenized only: length filter; 1 retains Chinese single characters.")
    character_ngram_max: int = Field(default=4, ge=2, le=6, description="Character strategy uses lengths 2 through this value.")


class TextPreparationInput(TextProcessingOptions):
    """Narrow preparation command accepted after Dataset references are staged."""

    model_config = ConfigDict(extra="forbid", strict=True)

    tokenizer_profile: TokenizerProfile = "multilingual_business_v1"
    phrase_mode: PhraseMode = "unigram"
    custom_dictionary_resources: list[StagedTextResourceInput] = Field(default_factory=list, max_length=4)
    stopword_resources: list[StagedTextResourceInput] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _resource_dataset_roles_must_be_unambiguous(self) -> Self:
        dictionary_ids = [resource.dataset_id for resource in self.custom_dictionary_resources]
        stopword_ids = [resource.dataset_id for resource in self.stopword_resources]
        _check_resource_ids(dictionary_ids, stopword_ids)
        return self


class TokenizeDatasetInput(TextPreparationInput):
    """Validated command passed from the Agent boundary into tokenization."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source_path: str
    name: str
    text_column: str | None = None
    text_column_index: ColumnIndex | None = None
    output: TokenOutput = Field(default="token_text", description=TOKEN_OUTPUT_DESCRIPTION)
    tokenizer_profile: TokenizerProfile = "zh_business_v1"
    id_columns: list[str] | None = None
    id_column_indexes: list[ColumnIndex] | None = None


class TokenizationReport(TypedDict):
    """token_text 模式保留源行，在 token_text 列写入以空格分隔的词，在 token_count 列写入该行词数。

    输出 CSV 中同名的 token_text 和 token_count 列会被替换，源文件不变。
    token_rows 模式跳过无词行，按 source_row_number、所选 id_columns、token_index、token 输出。
    按列名或索引选取的标识列均不能与 TOKEN_ROW_FIELDS 中的生成列同名。
    源行号和行内词序均从 1 开始。tokenized_row_count 统计有词的源行，output_row_count 统计 CSV 数据行。
    多语言配置还记录实际使用的准备规格和质量指标。
    """

    text_column: str
    id_columns: list[str]
    output: TokenOutput
    tokenizer_profile: TokenizerProfile
    source_row_count: int
    output_row_count: int
    tokenized_row_count: int
    empty_token_row_count: int
    token_count: int
    preparation_specification: NotRequired[dict[str, object]]
    preparation_quality: NotRequired[dict[str, object]]


class TokenizeDatasetResult(BaseModel):
    output_path: str
    report: TokenizationReport
