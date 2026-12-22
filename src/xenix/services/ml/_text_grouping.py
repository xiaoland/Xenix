"""Connected groups built from exact templates and near-duplicate text."""

from __future__ import annotations

import pandas as pd

from .digests import sha256_text

TEMPLATE_SIMILARITY_THRESHOLD = 0.8


class TextComponents:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, value: int) -> int:
        while self.parent[value] != value:
            self.parent[value] = self.parent[self.parent[value]]
            value = self.parent[value]
        return value

    def union(self, left: int, right: int) -> bool:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root == right_root:
            return False
        first, second = sorted((left_root, right_root))
        self.parent[second] = first
        return True

    def members(self) -> tuple[list[int], dict[int, list[int]]]:
        roots = [self.find(position) for position in range(len(self.parent))]
        members: dict[int, list[int]] = {}
        for position, root in enumerate(roots):
            members.setdefault(root, []).append(position)
        return roots, members

    def fingerprint_keys(self, prefix: str) -> pd.Series:
        roots, members = self.members()
        keys = {
            root: f"{prefix}-{sha256_text(','.join(str(position) for position in positions))[:24]}"
            for root, positions in members.items()
        }
        return pd.Series([keys[root] for root in roots], dtype="string")


def template_components(
    fingerprints: pd.Series,
    token_sets: tuple[frozenset[str], ...],
) -> tuple[TextComponents, int]:
    union = TextComponents(len(fingerprints.index))
    first_by_fingerprint: dict[str, int] = {}
    for position, fingerprint in enumerate(fingerprints.astype(str).tolist()):
        previous = first_by_fingerprint.setdefault(fingerprint, position)
        union.union(previous, position)

    inverted_index: dict[str, list[int]] = {}
    near_duplicate_edges = 0
    for position, tokens in enumerate(token_sets):
        candidates: set[int] = set()
        for token in tokens:
            candidates.update(inverted_index.get(token, []))
        for candidate in sorted(candidates):
            if _jaccard(tokens, token_sets[candidate]) >= TEMPLATE_SIMILARITY_THRESHOLD:
                near_duplicate_edges += int(union.union(candidate, position))
        for token in tokens:
            inverted_index.setdefault(token, []).append(position)
    return union, near_duplicate_edges


def connect_business_and_template_groups(business_keys: pd.Series, template_groups: pd.Series) -> pd.Series:
    union = TextComponents(len(template_groups.index))
    first_by_key: dict[str, int] = {}
    for position, template_key in enumerate(template_groups.astype(str).tolist()):
        previous = first_by_key.setdefault(f"template:{template_key}", position)
        union.union(previous, position)
    for position, business_key in enumerate(business_keys.astype(str).tolist()):
        if not business_key:
            continue
        previous = first_by_key.setdefault(f"business:{business_key}", position)
        union.union(previous, position)
    return union.fingerprint_keys("connected")


def _jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0
