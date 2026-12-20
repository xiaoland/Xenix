from __future__ import annotations

import math
from typing import Any

from ..exceptions import ValidationError

MAX_EMBEDDING_DIMENSIONS = 65_536


class EmbeddingValidationError(ValidationError):
    """A bounded embedding-domain failure safe to show outside the adapter."""


def parse_embeddings_response(
    payload: Any,
    *,
    expected_count: int,
    expected_dimensions: int | None,
) -> list[tuple[float, ...]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise EmbeddingValidationError(
            "Embedding provider returned an invalid response shape.",
            error_code="embedding_response_invalid_shape",
        )

    data = payload["data"]
    if len(data) != expected_count:
        raise EmbeddingValidationError(
            "Embedding provider returned an unexpected result count.",
            error_code="embedding_response_count_mismatch",
            error_details={"expected_count": expected_count, "actual_count": len(data)},
        )

    by_index: dict[int, tuple[float, ...]] = {}
    dimensions_seen: set[int] = set()
    for item in data:
        if not isinstance(item, dict):
            raise EmbeddingValidationError(
                "Embedding provider returned an invalid result item.",
                error_code="embedding_response_invalid_item",
            )

        index = item.get("index")
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 0
            or index >= expected_count
            or index in by_index
        ):
            raise EmbeddingValidationError(
                "Embedding provider returned an invalid result index.",
                error_code="embedding_response_invalid_index",
            )

        normalized_vector = _parse_vector(item.get("embedding"))
        by_index[index] = normalized_vector
        dimensions_seen.add(len(normalized_vector))

    _check_dimensions(dimensions_seen, expected_dimensions)
    return [by_index[index] for index in range(expected_count)]


def _check_dimensions(dimensions_seen: set[int], expected_dimensions: int | None) -> None:
    if len(dimensions_seen) != 1:
        raise EmbeddingValidationError(
            "Embedding provider returned mixed vector dimensions.",
            error_code="embedding_response_mixed_dimensions",
        )
    actual_dimensions = next(iter(dimensions_seen))
    if actual_dimensions > MAX_EMBEDDING_DIMENSIONS:
        raise EmbeddingValidationError(
            "Embedding provider returned an oversized vector.",
            error_code="embedding_response_dimension_too_large",
            error_details={"maximum_dimensions": MAX_EMBEDDING_DIMENSIONS},
        )
    if expected_dimensions is not None and actual_dimensions != expected_dimensions:
        raise EmbeddingValidationError(
            "Embedding provider returned an unexpected vector dimension.",
            error_code="embedding_response_dimension_mismatch",
            error_details={
                "expected_dimensions": expected_dimensions,
                "actual_dimensions": actual_dimensions,
            },
        )


def _parse_vector(raw_vector: object) -> tuple[float, ...]:
    if not isinstance(raw_vector, list) or not raw_vector:
        raise EmbeddingValidationError(
            "Embedding provider returned an invalid vector.",
            error_code="embedding_response_invalid_vector",
        )

    vector: list[float] = []
    for coordinate in raw_vector:
        if not isinstance(coordinate, (int, float)) or isinstance(coordinate, bool):
            raise EmbeddingValidationError(
                "Embedding provider returned a non-numeric vector.",
                error_code="embedding_response_invalid_vector_type",
            )
        try:
            numeric_coordinate = float(coordinate)
        except OverflowError, TypeError, ValueError:
            raise EmbeddingValidationError(
                "Embedding provider returned a non-numeric vector.",
                error_code="embedding_response_invalid_vector_type",
            ) from None
        if not math.isfinite(numeric_coordinate):
            raise EmbeddingValidationError(
                "Embedding provider returned a non-finite vector.",
                error_code="embedding_response_non_finite",
            )
        vector.append(numeric_coordinate)
    return tuple(vector)
