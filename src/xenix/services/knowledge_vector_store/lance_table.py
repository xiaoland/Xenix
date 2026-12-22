"""Operation-scoped native Lance handles and checks against the publication manifest."""

from __future__ import annotations

import gc
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ..vector_runtime import VectorRuntimeUnavailable
from .contracts import (
    TABLE_NAME,
    KnowledgeVectorRecord,
    KnowledgeVectorStoreError,
)
from .filesystem import (
    discard_exception_traceback,
)
from .manifest import (
    read_manifest,
    unit_ids_digest,
    validated_fingerprint,
    validated_positive_int,
    validated_unit_ids,
)

if TYPE_CHECKING:
    from ..storage.models import KnowledgeVectorGenerationRow


def write_lance_table(
    path: Path,
    records: Sequence[KnowledgeVectorRecord],
    *,
    dimensions: int,
) -> None:
    schema = None
    payload = None
    database = None
    table = None
    failed = False
    try:
        import lancedb
        import pyarrow as pa

        schema = pa.schema(
            [
                pa.field("unit_id", pa.int64(), nullable=False),
                pa.field(
                    "vector",
                    pa.list_(pa.float32(), dimensions),
                    nullable=False,
                ),
            ]
        )
        payload = pa.Table.from_pylist(
            [{"unit_id": record.unit_id, "vector": list(record.vector)} for record in records],
            schema=schema,
        )
        database = lancedb.connect(str(path))
        table = database.create_table(TABLE_NAME, data=payload, mode="create")
        if table.count_rows() != len(records):
            raise KnowledgeVectorStoreError()
    except Exception as exc:
        failed = True
        discard_exception_traceback(exc)
    finally:
        table = None
        database = None
        payload = None
        schema = None
        gc.collect()
    if failed:
        raise KnowledgeVectorStoreError() from None


def generation_matches(
    path: Path,
    *,
    expected_manifest: dict[str, object],
    expected_unit_ids: Sequence[int],
) -> bool:
    if not path.is_dir():
        return False
    if read_manifest(path) != expected_manifest:
        return False
    return _read_generation_unit_ids(
        path,
        expected_count=int(expected_manifest["unit_count"]),
        expected_dimensions=int(expected_manifest["dimensions"]),
    ) == list(expected_unit_ids)


def matches_publication(
    path: Path,
    generation: KnowledgeVectorGenerationRow,
    expected_unit_ids: Sequence[int] | None,
) -> bool:
    manifest = read_manifest(path)
    count = validated_positive_int(generation.unit_count)
    dimensions = validated_positive_int(generation.dimensions)
    if (
        manifest["generation_id"] != generation.id
        or manifest["corpus_fingerprint"] != validated_fingerprint(generation.corpus_fingerprint)
        or manifest["profile_fingerprint"] != validated_fingerprint(generation.profile_fingerprint)
        or manifest["unit_count"] != count
        or manifest["dimensions"] != dimensions
    ):
        return False
    unit_ids = _read_generation_unit_ids(path, expected_count=count, expected_dimensions=dimensions)
    if expected_unit_ids is not None and unit_ids != validated_unit_ids(expected_unit_ids):
        return False
    return manifest["unit_ids_sha256"] == unit_ids_digest(unit_ids)


def _read_generation_unit_ids(
    path: Path,
    *,
    expected_count: int,
    expected_dimensions: int,
) -> list[int]:
    database = None
    table = None
    schema = None
    vector_type = None
    query = None
    payload = None
    unit_id_column = None
    failed = False
    actual_unit_ids: list[int] = []
    try:
        import lancedb

        database = lancedb.connect(str(path))
        table = database.open_table(TABLE_NAME)
        schema = table.schema
        vector_type = schema.field("vector").type
        if table.count_rows() != expected_count or getattr(vector_type, "list_size", None) != expected_dimensions:
            raise KnowledgeVectorStoreError()
        else:
            query = table.search()
            query = query.select(["unit_id"])
            query = query.limit(expected_count + 1)
            payload = query.to_arrow()
            unit_id_column = payload.column("unit_id")
            actual_unit_ids = [int(value) for value in unit_id_column.to_pylist()]
            if len(actual_unit_ids) != expected_count:
                raise KnowledgeVectorStoreError()
            actual_unit_ids = validated_unit_ids(actual_unit_ids)
    except ImportError as exc:
        # A missing lazily loaded extension says nothing about the stored index.
        raise VectorRuntimeUnavailable() from exc
    except Exception as exc:
        failed = True
        discard_exception_traceback(exc)
    finally:
        unit_id_column = None
        payload = None
        query = None
        vector_type = None
        schema = None
        table = None
        database = None
        gc.collect()
    if failed:
        raise KnowledgeVectorStoreError() from None
    return actual_unit_ids
