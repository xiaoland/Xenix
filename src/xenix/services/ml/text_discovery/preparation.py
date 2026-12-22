"""Prepare eligible text rows and isolation groups for discovery engines."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ....exceptions import ValidationError
from .._text_grouping import template_components
from ..digests import sha256_json, sha256_text
from ..text_preparation import PreparedTextCorpus, TextPreparer
from .facts import PreparedDiscoveryCorpus, TextDiscoveryIsolationFacts


def prepare_discovery_corpus(
    dataframe: pd.DataFrame,
    *,
    text_column: str,
    business_group_column: str | None,
    preparer: TextPreparer,
    minimum_rows: int,
) -> PreparedDiscoveryCorpus:
    required = [text_column]
    if business_group_column is not None:
        required.append(business_group_column)
    missing = [column for column in required if column not in dataframe.columns]
    if missing:
        raise ValidationError(f"Text discovery columns are missing: {', '.join(missing)}.")
    if len(set(required)) != len(required):
        raise ValidationError("Text and optional business group columns must be distinct.")
    corpus = preparer.prepare_series(dataframe[text_column])
    eligible_mask = corpus.prepared_texts.ne("")
    source_positions = np.flatnonzero(eligible_mask.to_numpy(dtype=bool))
    if len(source_positions) < minimum_rows:
        raise ValidationError(f"Text discovery requires at least {minimum_rows} non-empty prepared rows.")
    eligible_corpus = _subset_corpus(corpus, source_positions)
    business_values = (
        dataframe.loc[eligible_mask, business_group_column].reset_index(drop=True)
        if business_group_column is not None
        else pd.Series([None] * len(source_positions), dtype="object")
    )
    connected, template_count, near_edges, business_count = _connected_discovery_groups(
        eligible_corpus,
        business_values,
    )
    preparation = corpus.quality_facts.model_copy(update={"eligible_row_count": len(source_positions)})
    isolation = TextDiscoveryIsolationFacts(
        business_group_supplied=business_group_column is not None,
        eligible_row_count=len(source_positions),
        business_group_count=business_count,
        template_group_count=template_count,
        connected_group_count=int(connected.nunique(dropna=False)),
        near_duplicate_edge_count=near_edges,
        group_assignment_digest=sha256_json(connected.astype(str).tolist(), allow_nan=False),
    )
    return PreparedDiscoveryCorpus(
        raw_texts=dataframe.loc[eligible_mask, text_column].astype("string").fillna("").reset_index(drop=True),
        prepared_texts=corpus.prepared_texts.loc[eligible_mask].reset_index(drop=True),
        source_positions=source_positions,
        connected_groups=connected,
        preparation=preparation,
        isolation=isolation,
    )


def _subset_corpus(corpus: PreparedTextCorpus, positions: np.ndarray) -> PreparedTextCorpus:
    return PreparedTextCorpus(
        token_rows=[corpus.token_rows[int(position)] for position in positions],
        prepared_texts=corpus.prepared_texts.iloc[positions].reset_index(drop=True),
        normalized_texts=corpus.normalized_texts.iloc[positions].reset_index(drop=True),
        exact_fingerprints=corpus.exact_fingerprints.iloc[positions].reset_index(drop=True),
        template_fingerprints=corpus.template_fingerprints.iloc[positions].reset_index(drop=True),
        token_sets=tuple(corpus.token_sets[int(position)] for position in positions),
        quality_facts=corpus.quality_facts,
    )


def _connected_discovery_groups(
    corpus: PreparedTextCorpus,
    business_values: pd.Series,
) -> tuple[pd.Series, int, int, int]:
    union, near_edges = template_components(corpus.template_fingerprints, corpus.token_sets)
    business_hashes: list[str] = []
    first_by_business: dict[str, int] = {}
    for position, value in enumerate(business_values.tolist()):
        key = "" if pd.isna(value) else sha256_text(str(value))
        business_hashes.append(key)
        if key:
            union.union(first_by_business.setdefault(key, position), position)
    roots, root_payloads = union.members()
    root_keys = {
        root: f"connected-{sha256_json([str(position) for position in members], allow_nan=False)[:24]}"
        for root, members in root_payloads.items()
    }
    template_count = int(corpus.template_fingerprints.nunique(dropna=False))
    return (
        pd.Series([root_keys[root] for root in roots], dtype="string"),
        template_count,
        near_edges,
        len({key for key in business_hashes if key}),
    )
