"""Independent retrieval diagnostics and ranking expectations for text fixtures."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from typing import Any

import pandas as pd


def json_digest(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()



def retrieval_diagnostics_oracle(
    result: pd.DataFrame,
    source: pd.DataFrame,
    *,
    query_position_column: str,
    apply_input_count: int | None = None,
) -> dict[str, Any]:
    eligible_source = source.loc[source["text"].fillna("").astype(str).str.strip().ne("")].reset_index(
        drop=True
    )
    source_positions = {
        str(document_id): position
        for position, document_id in enumerate(eligible_source["document_id"].tolist())
    }
    safe_rows: list[list[int | float]] = []
    grouped_ranks: dict[int, list[int]] = defaultdict(list)
    grouped_matches: dict[int, list[str]] = defaultdict(list)
    self_violations = 0
    for row in result.to_dict(orient="records"):
        if query_position_column == "query_document_id":
            query_position = source_positions[str(row[query_position_column])]
            query_id = str(row[query_position_column])
        else:
            query_position = int(row[query_position_column]) - 1
            query_id = str(row["document_id"])
        matched_id = str(row["matched_document_id"])
        rank = int(row["rank"])
        grouped_ranks[query_position].append(rank)
        grouped_matches[query_position].append(matched_id)
        self_violations += int(query_id == matched_id)
        safe_rows.append(
            [
                query_position,
                source_positions[matched_id],
                rank,
                round(float(row["similarity"]), 12),
            ]
        )
    return {
        "indexed_document_count": len(eligible_source.index),
        "inspected_query_count": (
            len(eligible_source.index)
            if query_position_column == "query_document_id"
            else apply_input_count
        ),
        "query_with_results_count": len(grouped_ranks),
        "maximum_effective_top_k": max(map(len, grouped_ranks.values()), default=0),
        "result_row_count": len(result.index),
        "self_match_violation_count": self_violations,
        "duplicate_match_violation_count": sum(
            len(values) - len(set(values)) for values in grouped_matches.values()
        ),
        "rank_sequence_violation_count": sum(
            ranks != list(range(1, len(ranks) + 1)) for ranks in grouped_ranks.values()
        ),
        "index_identity_digest": json_digest(
            [
                hashlib.sha256(str(value).encode("utf-8")).hexdigest()
                for value in eligible_source["document_id"].tolist()
            ]
        ),
        "result_digest": json_digest(safe_rows),
    }


def retrieval_ranking_oracle(
    result: pd.DataFrame,
    source: pd.DataFrame,
    *,
    top_k: int,
) -> dict[str, Any]:
    eligible = source.loc[source["text"].fillna("").astype(str).str.strip().ne("")].reset_index(
        drop=True
    )
    relevance_by_id = dict(
        zip(eligible["document_id"], eligible["relevance_group"], strict=True)
    )
    by_query = {
        str(query_id): frame.sort_values("rank", kind="stable")
        for query_id, frame in result.groupby("query_document_id", sort=False)
    }
    recalls: list[float] = []
    reciprocal_ranks: list[float] = []
    ndcgs: list[float] = []
    for query_id, query_group in relevance_by_id.items():
        relevant = {
            document_id
            for document_id, relevance_group in relevance_by_id.items()
            if document_id != query_id and relevance_group == query_group
        }
        if not relevant:
            continue
        ranked = by_query.get(query_id, pd.DataFrame())
        hits = (
            [int(str(value) in relevant) for value in ranked["matched_document_id"].tolist()[:top_k]]
            if not ranked.empty
            else []
        )
        recalls.append(sum(hits) / len(relevant))
        reciprocal_ranks.append(
            next((1.0 / rank for rank, hit in enumerate(hits, start=1) if hit), 0.0)
        )
        dcg = sum(hit / math.log2(rank + 1) for rank, hit in enumerate(hits, start=1))
        ideal = sum(
            1.0 / math.log2(rank + 1)
            for rank in range(1, min(len(relevant), top_k) + 1)
        )
        ndcgs.append(dcg / ideal if ideal else 0.0)
    return {
        "evaluated_query_count": len(recalls),
        "recall_at_k": sum(recalls) / len(recalls),
        "mrr_at_k": sum(reciprocal_ranks) / len(reciprocal_ranks),
        "ndcg_at_k": sum(ndcgs) / len(ndcgs),
    }
