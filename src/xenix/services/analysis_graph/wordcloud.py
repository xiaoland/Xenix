from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd
import wordcloud as wordcloud_module
from wordcloud import WordCloud

from ...config import AppPaths
from ...exceptions import ValidationError
from .contracts import (
    MAX_OUTPUT_BYTES,
    MAX_SPEC_BYTES,
    GraphDatasetResult,
    WordCloudOptions,
    WordCloudParameters,
    WordCloudSpec,
    _PreparedWordcloud,
    spec_json,
)
from .svg import SVG_NS, SVG_STYLE_TAGS, serialize_svg, write_svg_output
from .wordcloud_preparation import (
    DEFAULT_RANK_TIER_PALETTE,
    MIN_RECOMMENDED_TERMS,
    prepare_wordcloud,
    raise_wordcloud_error,
)

_WORDCLOUD_RANDOM_STATE = 42
_WORDCLOUD_BACKGROUND_COLOR = "white"
_WORDCLOUD_MAX_FAILED_TERM_RATIO = 0.2
_WORDCLOUD_MAX_FAILED_TERM_COUNT = 8
_WORDCLOUD_MARGIN = 1
_WORDCLOUD_TITLE_HEIGHT = 40
_WORDCLOUD_TITLE_Y = 26
_WORDCLOUD_TITLE_FONT_SIZE = 18


def graph_wordcloud_dataset(
    paths: AppPaths,
    *,
    user_spec: WordCloudSpec,
    frame: pd.DataFrame,
    dataset_name: str,
) -> GraphDatasetResult:
    serialized = spec_json(user_spec.model_dump(exclude_none=True), field_name="wordcloud_spec")
    if len(serialized.encode("utf-8")) > MAX_SPEC_BYTES:
        raise ValidationError(f"analysis.graph wordcloud_spec cannot exceed {MAX_SPEC_BYTES} bytes.")

    prepared = prepare_wordcloud(user_spec, frame, dataset_name)
    font_path = _resolve_wordcloud_font_path(prepared.contains_cjk)
    svg = _render_wordcloud_svg(prepared, font_path)
    output_bytes = len(svg.encode("utf-8"))
    if output_bytes > MAX_OUTPUT_BYTES:
        raise ValidationError(
            "analysis.graph rendered SVG is too large. Reduce the canvas size, top_n, or font_size_range."
        )

    output_path = write_svg_output(paths, svg=svg, dataset_name=dataset_name, suffix="wordcloud")
    options: WordCloudOptions = {
        "top_n": prepared.top_n,
        "prefer_horizontal": prepared.prefer_horizontal,
        "font_size_range": [prepared.min_font_size, prepared.max_font_size],
        "color_mode": prepared.color_mode,
        "color_field": prepared.color_field,
    }
    parameters: WordCloudParameters = {
        **options,
        "width": prepared.width,
        "height": prepared.height,
        "referenced_fields": prepared.referenced_fields,
        "random_state": _WORDCLOUD_RANDOM_STATE,
        "margin": _WORDCLOUD_MARGIN,
        "background_color": _WORDCLOUD_BACKGROUND_COLOR,
        "collocations": False,
        "normalize_plurals": False,
        "font": font_path.name if font_path is not None else None,
        "colors": prepared.color_by_word,
    }
    return GraphDatasetResult(
        effective_parameters=parameters,
        output_path=str(output_path.resolve()),
        graph_metadata={
            "renderer": "wordcloud",
            "renderer_version": getattr(wordcloud_module, "__version__", None),
            "spec_format": "wordcloud",
            "dataset_name": dataset_name,
            "title": prepared.title,
            "row_count": int(len(frame.index)),
            "rendered_row_count": prepared.rendered_row_count,
            "truncated": prepared.truncated,
            "referenced_fields": prepared.referenced_fields,
            "generated_fields": [],
            "warnings": prepared.warnings,
            "output_bytes": output_bytes,
            "wordcloud_options": options,
        },
    )


def _render_wordcloud_svg(prepared: _PreparedWordcloud, font_path: Path | None) -> str:
    def color_func(word: object, *args: object, **kwargs: object) -> str:
        return prepared.color_by_word.get(str(word), DEFAULT_RANK_TIER_PALETTE[-1])

    try:
        cloud = WordCloud(
            width=prepared.width,
            height=prepared.height,
            background_color=_WORDCLOUD_BACKGROUND_COLOR,
            prefer_horizontal=prepared.prefer_horizontal,
            min_font_size=prepared.min_font_size,
            max_font_size=prepared.max_font_size,
            font_path=str(font_path) if font_path is not None else None,
            color_func=color_func,
            random_state=_WORDCLOUD_RANDOM_STATE,
            margin=_WORDCLOUD_MARGIN,
            collocations=False,
            normalize_plurals=False,
        )
        cloud.generate_from_frequencies(prepared.frequencies)
    except Exception as exc:
        raise_wordcloud_error(
            "analysis.graph could not render the wordcloud.",
            error_code="wordcloud_render_failed",
            error_details={
                "width": prepared.width,
                "height": prepared.height,
                "top_n": prepared.top_n,
            },
            repair_hints=[
                "Reduce top_n or long labels when the cloud is too dense.",
                "Use the denser font_size_range [10, 42] when terms are many or labels are long.",
            ],
        )
        raise AssertionError("unreachable") from exc

    _check_placement(len(getattr(cloud, "layout_", []) or []), len(prepared.frequencies))
    try:
        svg = cloud.to_svg(embed_font=False)
        svg = _inject_wordcloud_tooltips(svg, prepared.tooltip_by_word)
        svg = _add_wordcloud_title(
            svg=svg,
            title=prepared.title,
            width=prepared.width,
            height=prepared.height,
        )
    except Exception as exc:
        raise_wordcloud_error(
            "analysis.graph rendered the wordcloud layout but could not finalize the SVG.",
            error_code="wordcloud_svg_finalize_failed",
            retryable=False,
        )
        raise AssertionError("unreachable") from exc

    if not isinstance(svg, str) or not svg.lstrip().startswith("<svg"):
        raise ValidationError("analysis.graph renderer did not return a valid SVG image.")
    return svg


def _check_placement(visible_terms: int, total_terms: int) -> None:
    if visible_terms == 0:
        raise_wordcloud_error(
            "analysis.graph wordcloud rendered no visible terms.",
            error_code="wordcloud_rendered_no_terms",
            error_details={"visible_terms": 0, "total_terms": total_terms},
        )
    failed_terms = max(0, total_terms - visible_terms)
    minimum_readable_terms = min(total_terms, MIN_RECOMMENDED_TERMS)
    if (
        visible_terms < minimum_readable_terms
        and failed_terms > _WORDCLOUD_MAX_FAILED_TERM_COUNT
        and failed_terms / max(total_terms, 1) > _WORDCLOUD_MAX_FAILED_TERM_RATIO
    ):
        raise_wordcloud_error(
            "analysis.graph wordcloud could not place enough terms.",
            error_code="wordcloud_term_placement_failed",
            error_details={
                "visible_terms": visible_terms,
                "failed_terms": failed_terms,
                "total_terms": total_terms,
            },
            repair_hints=[
                "Reduce top_n or enlarge width and height before retrying.",
                "Use shorter labels or pre-aggregate similar variants upstream.",
            ],
        )


def _inject_wordcloud_tooltips(svg: str, tooltip_by_word: dict[str, str]) -> str:
    root = ET.fromstring(svg)
    for element in root.iter(f"{{{SVG_NS}}}text"):
        word = (element.text or "").strip()
        if not word or word not in tooltip_by_word:
            continue
        element.text = None
        title = ET.Element(f"{{{SVG_NS}}}title")
        title.text = tooltip_by_word[word]
        title.tail = word
        element.insert(0, title)
    return serialize_svg(root)


def _add_wordcloud_title(*, svg: str, title: str, width: int, height: int) -> str:
    root = ET.fromstring(svg)
    content_group = ET.Element(f"{{{SVG_NS}}}g", {"transform": f"translate(0,{_WORDCLOUD_TITLE_HEIGHT})"})
    content_children = [child for child in list(root) if child.tag not in SVG_STYLE_TAGS]
    for child in content_children:
        root.remove(child)
        if _is_wordcloud_background_rect(child):
            continue
        content_group.append(child)

    total_height = height + _WORDCLOUD_TITLE_HEIGHT
    root.set("height", str(total_height))
    root.set("viewBox", f"0 0 {width} {total_height}")

    insertion_index = len(list(root))
    for index, child in enumerate(list(root)):
        if child.tag not in SVG_STYLE_TAGS:
            insertion_index = index
            break

    background = ET.Element(
        f"{{{SVG_NS}}}rect",
        {
            "width": "100%",
            "height": "100%",
            "style": f"fill:{_WORDCLOUD_BACKGROUND_COLOR}",
        },
    )
    title_element = ET.Element(
        f"{{{SVG_NS}}}text",
        {
            "x": str(width // 2),
            "y": str(_WORDCLOUD_TITLE_Y),
            "text-anchor": "middle",
            "font-size": str(_WORDCLOUD_TITLE_FONT_SIZE),
            "font-weight": "600",
            "style": "fill:#172033",
        },
    )
    title_element.text = title
    root.insert(insertion_index, background)
    root.insert(insertion_index + 1, title_element)
    root.append(content_group)
    return serialize_svg(root)


def _is_wordcloud_background_rect(element: ET.Element) -> bool:
    if element.tag != f"{{{SVG_NS}}}rect":
        return False
    width = str(element.attrib.get("width") or "").strip()
    height = str(element.attrib.get("height") or "").strip()
    if width != "100%" or height != "100%":
        return False
    style = str(element.attrib.get("style") or "").replace(" ", "").lower()
    if f"fill:{_WORDCLOUD_BACKGROUND_COLOR}".lower() in style:
        return True
    fill = str(element.attrib.get("fill") or "").strip().lower()
    return fill == _WORDCLOUD_BACKGROUND_COLOR.lower()


def _resolve_wordcloud_font_path(contains_cjk: bool) -> Path | None:
    candidates: list[Path] = []
    env_value = str(os.environ.get("XENIX_WORDCLOUD_FONT_PATH") or "").strip()
    if env_value:
        candidates.append(Path(env_value).expanduser())
    candidates.extend(
        [
            Path(r"C:\Windows\Fonts\msyh.ttc"),
            Path(r"C:\Windows\Fonts\simhei.ttf"),
            Path(r"C:\Windows\Fonts\segoeui.ttf"),
            Path(r"C:\Windows\Fonts\arial.ttf"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
            Path("/Library/Fonts/Arial Unicode.ttf"),
        ]
    )
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate
    if contains_cjk:
        raise_wordcloud_error(
            "analysis.graph could not find a usable CJK font for the wordcloud renderer.",
            error_code="wordcloud_font_unavailable",
            retryable=False,
        )
    return None
