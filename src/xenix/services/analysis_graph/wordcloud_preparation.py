from __future__ import annotations

import math
import re
from typing import Any

import pandas as pd

from ...exceptions import ValidationError
from .contracts import (
    MAX_COLUMNS_IN_ERROR,
    WordCloudSpec,
    _PreparedWordcloud,
)

_WORDCLOUD_DEFAULT_WIDTH = 720
_WORDCLOUD_DEFAULT_HEIGHT = 420
_WORDCLOUD_DEFAULT_TOP_N = 80
MIN_RECOMMENDED_TERMS = 20
_WORDCLOUD_DENSE_TERM_THRESHOLD = 40
_WORDCLOUD_DEFAULT_FONT_SIZE_RANGE = (12, 56)
_WORDCLOUD_DENSE_FONT_SIZE_RANGE = (10, 42)
_WORDCLOUD_DEFAULT_PREFER_HORIZONTAL = 0.85
DEFAULT_RANK_TIER_PALETTE = ["#1f4e79", "#4f7cac", "#b8c5d6"]
_WORDCLOUD_DEFAULT_SEMANTIC_PALETTE = ["#1f4e79", "#c06c4e", "#6e8b3d", "#2f7d65", "#8f5f3f", "#5078a0"]
_WORDCLOUD_MAX_PALETTE_SIZE = 8

_WORDCLOUD_WORD_FIELD = "word"
_WORDCLOUD_COUNT_FIELD = "count"
_WORDCLOUD_UNSPECIFIED_GROUP = "unspecified"
_WORDCLOUD_REPAIR_HINTS = [
    "Use data.query or data.transform first to produce a chart-ready frequency table, usually with exact columns `word` and `count`.",
    "For Chinese raw text, segment upstream first. Do not pass raw sentences or rely on countpattern-like tokenization here.",
    "Keep the cloud focused on roughly the Top 20-80 terms and remove blank or meaningless tokens upstream.",
]
_CJK_RE = re.compile(r"[\u3400-\u9fff]")


def prepare_wordcloud(
    user_spec: WordCloudSpec,
    frame: pd.DataFrame,
    dataset_name: str,
) -> _PreparedWordcloud:
    title = (user_spec.title or "").strip() or dataset_name
    word_field = user_spec.word_field or _WORDCLOUD_WORD_FIELD
    count_field = user_spec.count_field or _WORDCLOUD_COUNT_FIELD
    top_n = user_spec.top_n or _WORDCLOUD_DEFAULT_TOP_N
    width = user_spec.width or _WORDCLOUD_DEFAULT_WIDTH
    height = user_spec.height or _WORDCLOUD_DEFAULT_HEIGHT
    prefer_horizontal = user_spec.prefer_horizontal or _WORDCLOUD_DEFAULT_PREFER_HORIZONTAL
    color_mode = user_spec.color_mode or "rank_tier"
    color_field = user_spec.color_field
    if color_mode == "field" and color_field is None:
        raise_wordcloud_error(
            "analysis.graph wordcloud_spec.color_mode='field' requires color_field.",
            error_code="wordcloud_color_field_required",
            error_details={"color_mode": color_mode},
        )
    if color_mode != "field" and color_field is not None:
        raise ValidationError("analysis.graph wordcloud_spec.color_field is only allowed when color_mode is 'field'.")

    columns = [str(column) for column in frame.columns]
    required_fields = [
        ("word", word_field),
        ("count", count_field),
    ]
    if color_field is not None:
        required_fields.append(("color", color_field))
    _validate_wordcloud_required_fields(required_fields, columns)

    prepared_frame, warnings, truncated = _prepare_wordcloud_frame(
        frame=frame,
        word_field=word_field,
        count_field=count_field,
        color_field=color_field,
        top_n=top_n,
    )
    words = prepared_frame[word_field].tolist()
    contains_cjk = any(_contains_cjk(word) for word in words)
    font_size_range = _font_size_range_option(
        user_spec.font_size_range,
        words=words,
    )
    palette, palette_warnings = _wordcloud_palette(
        raw_palette=user_spec.palette,
        color_mode=color_mode,
        category_count=int(prepared_frame[color_field].nunique()) if color_field is not None else 0,
    )
    warnings.extend(palette_warnings)
    frequencies = {
        str(word): float(count)
        for word, count in zip(prepared_frame[word_field].tolist(), prepared_frame[count_field].tolist(), strict=False)
    }
    color_by_word, tooltip_by_word = _wordcloud_annotations(
        frame=prepared_frame,
        word_field=word_field,
        count_field=count_field,
        color_mode=color_mode,
        color_field=color_field,
        palette=palette,
    )
    return _PreparedWordcloud(
        title=title,
        width=width,
        height=height,
        referenced_fields=sorted(field for _role, field in required_fields),
        rendered_row_count=int(len(prepared_frame.index)),
        truncated=truncated,
        warnings=warnings,
        frequencies=frequencies,
        tooltip_by_word=tooltip_by_word,
        color_by_word=color_by_word,
        min_font_size=font_size_range[0],
        max_font_size=font_size_range[1],
        prefer_horizontal=prefer_horizontal,
        contains_cjk=contains_cjk,
        color_mode=color_mode,
        color_field=color_field,
        top_n=top_n,
    )


def _validate_wordcloud_required_fields(
    required_fields: list[tuple[str, str]],
    available_columns: list[str],
) -> None:
    missing_fields = [(role, field) for role, field in required_fields if field not in available_columns]
    if not missing_fields:
        return
    role, missing_field = missing_fields[0]
    raise_wordcloud_error(
        f"analysis.graph wordcloud_spec {role} field '{missing_field}' was not found in the dataset.",
        error_code=f"wordcloud_{role}_field_missing",
        error_details={
            "requested_field": missing_field,
            "available_columns": available_columns[:MAX_COLUMNS_IN_ERROR],
        },
    )


def _prepare_wordcloud_frame(
    *,
    frame: pd.DataFrame,
    word_field: str,
    count_field: str,
    color_field: str | None,
    top_n: int,
) -> tuple[pd.DataFrame, list[str], bool]:
    warnings: list[str] = []
    prepared = pd.DataFrame()
    prepared[word_field] = frame[word_field].where(pd.notna(frame[word_field]), "").astype(str).str.strip()
    prepared[count_field] = pd.to_numeric(frame[count_field], errors="coerce")
    if color_field is not None:
        prepared[color_field] = frame[color_field].where(pd.notna(frame[color_field]), "").astype(str).str.strip()
        blank_groups = int(prepared[color_field].eq("").sum())
        if blank_groups:
            prepared.loc[prepared[color_field].eq(""), color_field] = _WORDCLOUD_UNSPECIFIED_GROUP
            warnings.append(
                f"Wordcloud filled {blank_groups} blank `{color_field}` values as `{_WORDCLOUD_UNSPECIFIED_GROUP}`."
            )

    valid_mask = prepared[word_field].ne("") & prepared[count_field].notna() & prepared[count_field].gt(0)
    removed_rows = int((~valid_mask).sum())
    if removed_rows:
        warnings.append(f"Wordcloud ignored {removed_rows} rows with blank words or non-positive counts.")

    prepared = prepared.loc[valid_mask].copy()
    if prepared.empty:
        raise_wordcloud_error(
            "analysis.graph wordcloud requires at least one non-empty word with a positive count.",
            error_code="wordcloud_no_valid_terms",
            error_details={"word_field": word_field, "count_field": count_field},
        )

    prepared = _aggregate_terms(prepared, word_field, count_field, color_field, warnings)

    prepared.sort_values(
        by=[count_field, word_field],
        ascending=[False, True],
        kind="mergesort",
        inplace=True,
    )
    total_terms = int(len(prepared.index))
    truncated = total_terms > top_n
    if truncated:
        warnings.append(f"Wordcloud rendered the top {top_n} terms by `{count_field}` for readability.")
        prepared = prepared.head(top_n).copy()
    elif total_terms < MIN_RECOMMENDED_TERMS:
        warnings.append(
            f"Wordcloud dataset contains only {total_terms} terms. "
            f"Top {MIN_RECOMMENDED_TERMS}+ usually reads better when the source supports it."
        )
    return prepared, warnings, truncated


def _wordcloud_annotations(
    *,
    frame: pd.DataFrame,
    word_field: str,
    count_field: str,
    color_mode: str,
    color_field: str | None,
    palette: list[str],
) -> tuple[dict[str, str], dict[str, str]]:
    records = frame.to_dict(orient="records")
    color_by_word: dict[str, str] = {}
    tooltip_by_word: dict[str, str] = {}
    if color_mode == "rank_tier":
        tier_palette = _wordcloud_rank_tier_palette(palette)
        for index, record in enumerate(records):
            word = str(record[word_field])
            count_text = _format_wordcloud_count(record[count_field])
            tier = _wordcloud_color_tier(index=index, term_count=len(records))
            color_by_word[word] = tier_palette[tier]
            tooltip_by_word[word] = f"{word}: {count_text}"
        return color_by_word, tooltip_by_word

    assert color_field is not None
    category_order: list[str] = []
    for record in records:
        category = str(record[color_field])
        if category not in category_order:
            category_order.append(category)
    category_colors = {category: palette[index] for index, category in enumerate(category_order)}
    for record in records:
        word = str(record[word_field])
        category = str(record[color_field])
        count_text = _format_wordcloud_count(record[count_field])
        color_by_word[word] = category_colors[category]
        tooltip_by_word[word] = f"{word}: {count_text} | {color_field}: {category}"
    return color_by_word, tooltip_by_word


def _wordcloud_rank_tier_palette(palette: list[str]) -> dict[str, str]:
    if len(palette) == 2:
        return {"top": palette[0], "mid": palette[1], "tail": palette[1]}
    return {"top": palette[0], "mid": palette[1], "tail": palette[2]}


def _wordcloud_color_tier(*, index: int, term_count: int) -> str:
    top_cut = max(1, math.ceil(term_count * 0.2))
    mid_cut = max(top_cut, math.ceil(term_count * 0.5))
    if index < top_cut:
        return "top"
    if index < mid_cut:
        return "mid"
    return "tail"


def _wordcloud_palette(
    *,
    raw_palette: list[str] | None,
    color_mode: str,
    category_count: int,
) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    if raw_palette is None:
        palette = (
            list(DEFAULT_RANK_TIER_PALETTE) if color_mode == "rank_tier" else list(_WORDCLOUD_DEFAULT_SEMANTIC_PALETTE)
        )
    else:
        if not raw_palette:
            raise ValidationError("analysis.graph wordcloud_spec.palette must be a non-empty color list.")
        palette = [value.strip() for value in raw_palette if value.strip()]
        if not palette:
            raise ValidationError("analysis.graph wordcloud_spec.palette must contain non-empty color strings.")
        if len(palette) > _WORDCLOUD_MAX_PALETTE_SIZE:
            raise ValidationError(
                f"analysis.graph wordcloud_spec.palette cannot exceed {_WORDCLOUD_MAX_PALETTE_SIZE} colors."
            )

    if color_mode == "rank_tier":
        if len(palette) < 2:
            raise_wordcloud_error(
                "analysis.graph wordcloud_spec rank-tier palette needs at least 2 colors.",
                error_code="wordcloud_palette_too_small",
                error_details={"palette_size": len(palette)},
            )
        if len(palette) > 3:
            warnings.append("Wordcloud rank-tier coloring used only the first 3 palette colors.")
            palette = palette[:3]
        return palette, warnings

    if category_count > len(palette):
        raise_wordcloud_error(
            "analysis.graph wordcloud_spec palette is too small for the semantic color groups.",
            error_code="wordcloud_palette_too_small",
            error_details={"palette_size": len(palette), "category_count": category_count},
            repair_hints=["Reduce category, sentiment, or source groups upstream, or provide a longer palette."],
        )
    return palette, warnings


def _contains_cjk(value: str) -> bool:
    return bool(_CJK_RE.search(value))


def _font_size_range_option(value: list[float] | None, *, words: list[str]) -> tuple[int, int]:
    if value is None:
        return _default_wordcloud_font_size_range(words)
    low, high = value
    low_int = int(low)
    high_int = int(high)
    if not (1 <= low_int < high_int <= 200):
        raise ValidationError("analysis.graph wordcloud_spec.font_size_range must satisfy 1 <= min < max <= 200.")
    return low_int, high_int


def _default_wordcloud_font_size_range(words: list[str]) -> tuple[int, int]:
    longest_word = max((len(word) for word in words), default=0)
    if len(words) >= _WORDCLOUD_DENSE_TERM_THRESHOLD or longest_word >= 8:
        return _WORDCLOUD_DENSE_FONT_SIZE_RANGE
    return _WORDCLOUD_DEFAULT_FONT_SIZE_RANGE


def _format_wordcloud_count(value: Any) -> str:
    try:
        numeric = float(value)
    except TypeError, ValueError:
        return str(value)
    if numeric.is_integer():
        return str(int(numeric))
    return f"{numeric:.4g}"


def raise_wordcloud_error(
    message: str,
    *,
    error_code: str,
    error_details: dict[str, Any] | None = None,
    repair_hints: list[str] | None = None,
    retryable: bool = True,
) -> None:
    hints = list(_WORDCLOUD_REPAIR_HINTS)
    if repair_hints:
        hints.extend(repair_hints)
    raise ValidationError(
        message,
        error_code=error_code,
        error_details=error_details,
        repair_hints=hints,
        retryable=retryable,
    )


def _aggregate_terms(
    prepared: pd.DataFrame,
    word_field: str,
    count_field: str,
    color_field: str | None,
    warnings: list[str],
) -> pd.DataFrame:
    initial_rows = int(len(prepared.index))
    if color_field is None:
        prepared = prepared.groupby(word_field, as_index=False, sort=False)[count_field].sum()
        if len(prepared.index) < initial_rows:
            warnings.append("Wordcloud aggregated duplicate words by summed counts.")
    else:
        prepared = prepared.groupby([word_field, color_field], as_index=False, sort=False)[count_field].sum()
        if len(prepared.index) < initial_rows:
            warnings.append("Wordcloud aggregated duplicate word/group rows by summed counts.")
        repeated_words = int(prepared[word_field].duplicated(keep=False).sum())
        if repeated_words:
            warnings.append(
                "Wordcloud kept the highest-count semantic group when the same word appeared in multiple groups."
            )
        prepared.sort_values(
            by=[count_field, word_field, color_field],
            ascending=[False, True, True],
            kind="mergesort",
            inplace=True,
        )
        prepared = prepared.drop_duplicates(subset=[word_field], keep="first").copy()
    return prepared
