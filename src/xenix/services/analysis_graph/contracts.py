from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlmodel import SQLModel

from ...exceptions import ValidationError

MIN_WIDTH = 200
MAX_WIDTH = 1600
MIN_HEIGHT = 160
MAX_HEIGHT = 1200
MAX_SPEC_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_COLUMNS_IN_ERROR = 30


type ColumnName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class WordCloudSpec(BaseModel):
    """词频表词云，默认 720 × 420。颜色分组与列存在性在读取当前表后核对。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


    title: str | None = None
    word_field: ColumnName | None = Field(
        default=None,
        description="Term column; defaults to word.",
    )
    count_field: ColumnName | None = Field(
        default=None,
        description="Positive frequency column; defaults to count.",
    )
    top_n: Annotated[int, Field(ge=20, le=80)] | None = Field(
        default=None,
        description="Number of top terms; defaults to 80.",
    )
    width: Annotated[int, Field(ge=200, le=1600)] | None = Field(
        default=None,
        description="Width in pixels.",
    )
    height: Annotated[int, Field(ge=160, le=1200)] | None = Field(
        default=None,
        description="Height in pixels.",
    )
    prefer_horizontal: Annotated[float, Field(ge=0.8, le=1.0)] | None = Field(
        default=None,
        description="Horizontal term fraction; defaults to 0.85.",
    )
    font_size_range: Annotated[list[float], Field(min_length=2, max_length=2)] | None = Field(
        default=None,
        description="[min, max] font size; defaults to [12, 56], or [10, 42] for dense clouds.",
    )
    color_mode: Literal["rank_tier", "field"] | None = Field(
        default=None,
        description="rank_tier colors by frequency; field colors by an existing category column.",
    )
    color_field: ColumnName | None = Field(
        default=None,
        description="Category column required for field coloring.",
    )
    palette: list[str] | None = Field(
        default=None,
        description="Colors for rank tiers or categories.",
    )


class GraphSpec(BaseModel):
    """Vega-Lite 与词云必须且只能选一个。两种渲染器都只读取绑定数据集。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    spec: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Vega-Lite JSON. Xenix supplies data; omit data and datasets."
        ),
    )
    wordcloud_spec: WordCloudSpec | None = Field(
        default=None,
        description=(
            "Word cloud from term-frequency columns, not raw sentences. Use exactly one of spec or wordcloud_spec."
        ),
    )

    @model_validator(mode="after")
    def _exactly_one_graph_mode(self) -> GraphSpec:
        if (self.spec is None) == (self.wordcloud_spec is None):
            raise ValueError("analysis.graph requires exactly one of spec or wordcloud_spec.")
        if self.spec == {}:
            raise ValueError("analysis.graph spec cannot be empty.")
        return self

    def for_dataset(self, *, source_path: str, dataset_name: str) -> GraphDatasetInput:
        """将已校验规格绑定到数据集，不复制工具调用的解释或其他参数。"""
        return GraphDatasetInput.model_construct(
            source_path=source_path, dataset_name=dataset_name, spec=self.spec, wordcloud_spec=self.wordcloud_spec,
        )


class GraphDatasetInput(GraphSpec):
    source_path: str
    dataset_name: str


class GraphMetadata(TypedDict):
    renderer: str
    renderer_version: str | None
    dataset_name: str
    title: str
    row_count: int
    rendered_row_count: int
    truncated: bool
    referenced_fields: list[str]
    generated_fields: list[str]
    warnings: list[str]
    output_bytes: int


class VegaLiteMetadata(GraphMetadata):
    spec_format: Literal["vega-lite"]
    schema: str


class WordCloudOptions(TypedDict):
    top_n: int
    prefer_horizontal: float
    font_size_range: list[int]
    color_mode: Literal["rank_tier", "field"]
    color_field: str | None


class WordCloudMetadata(GraphMetadata):
    spec_format: Literal["wordcloud"]
    wordcloud_options: WordCloudOptions


class WordCloudParameters(WordCloudOptions):
    width: int
    height: int
    referenced_fields: list[str]
    random_state: int
    margin: int
    background_color: str
    collocations: bool
    normalize_plurals: bool
    font: str | None
    colors: dict[str, str]


@dataclass(frozen=True)
class GraphDatasetResult:
    """新生成的 SVG 和可登记的审计信息。Vega-Lite 参数去掉注入的数据行，词云参数记录实际布局与配色。"""

    output_path: str
    graph_metadata: VegaLiteMetadata | WordCloudMetadata
    effective_parameters: dict[str, Any] | WordCloudParameters


class _FieldScan(SQLModel):
    referenced_fields: set[str] = Field(default_factory=set)
    generated_fields: set[str] = Field(default_factory=set)


class _PreparedSpec(SQLModel):
    spec: dict[str, Any]
    title: str
    schema_url: str
    rendered_row_count: int
    truncated: bool
    referenced_fields: list[str]
    generated_fields: list[str]
    warnings: list[str]


@dataclass(frozen=True)
class _PreparedWordcloud:
    title: str
    width: int
    height: int
    referenced_fields: list[str]
    rendered_row_count: int
    truncated: bool
    warnings: list[str]
    frequencies: dict[str, float]
    tooltip_by_word: dict[str, str]
    color_by_word: dict[str, str]
    min_font_size: int
    max_font_size: int
    prefer_horizontal: float
    contains_cjk: bool
    color_mode: Literal["rank_tier", "field"]
    color_field: str | None
    top_n: int


def spec_json(spec: dict[str, object], *, field_name: str) -> str:
    try:
        return json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"analysis.graph {field_name} must be JSON-serializable.") from exc
