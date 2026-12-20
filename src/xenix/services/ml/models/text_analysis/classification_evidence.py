from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .....exceptions import ValidationError
from ...contracts import PreparationFacts, SplitFacts
from ...preparation import PreparedSupervisedSplit, attach_evaluation_context
from ...text_preparation import TextLeakageFacts, TextPreparationQualityFacts, TextVectorizationFacts
from .._text_helpers import _as_text_series

_TEXT_EVALUATION_CONTEXT_KEY = "xenix.text_classification_context.v1"


@dataclass(frozen=True)
class TextFitEvidence:
    preparation: TextPreparationQualityFacts
    leakage: TextLeakageFacts
    vectorization: TextVectorizationFacts


def save_holdout(
    path: Path,
    split: PreparedSupervisedSplit,
    columns: tuple[str, str],
    preparation_facts: PreparationFacts,
    text_facts: TextFitEvidence,
) -> None:
    text_column, target_column = columns
    holdout = pd.DataFrame({
        text_column: split.holdout_features.tolist(),
        target_column: split.holdout_target.tolist(),
    })
    attach_evaluation_context(
        holdout,
        training_target=split.train_target,
        split_facts=split.split_facts,
        preparation_facts=preparation_facts,
    )
    holdout.attrs[_TEXT_EVALUATION_CONTEXT_KEY] = {
        "text_preparation_facts": text_facts.preparation.model_dump(mode="json"),
        "text_leakage_facts": text_facts.leakage.model_dump(mode="json"),
        "text_vectorization_facts": text_facts.vectorization.model_dump(mode="json"),
    }
    holdout.to_pickle(path)


def read_text_fit_evidence(holdout: pd.DataFrame) -> TextFitEvidence:
    payload = holdout.attrs.get(_TEXT_EVALUATION_CONTEXT_KEY)
    if not isinstance(payload, dict):
        raise ValidationError(
            "The holdout artifact predates retained multilingual text evidence; retrain before evaluation."
        )
    return TextFitEvidence(
        TextPreparationQualityFacts.model_validate(payload.get("text_preparation_facts")),
        TextLeakageFacts.model_validate(payload.get("text_leakage_facts")),
        TextVectorizationFacts.model_validate(payload.get("text_vectorization_facts")),
    )


def verify_recomputed_text_context(
    holdout: pd.DataFrame,
    split: PreparedSupervisedSplit,
    columns: tuple[str, str],
    stored_split: SplitFacts,
    stored_text_facts: TextFitEvidence,
    recomputed_text_facts: TextFitEvidence,
) -> None:
    if stored_split.model_dump(mode="json") != split.split_facts.model_dump(mode="json"):
        raise ValidationError("Recomputed text split facts do not match the private FIT evidence.")
    if stored_text_facts != recomputed_text_facts:
        raise ValidationError(
            "Recomputed text preparation, leakage, or train-only vocabulary facts do not match the private FIT evidence."
        )
    text_column, target_column = columns
    if text_column not in holdout.columns or target_column not in holdout.columns:
        raise ValidationError("The private text holdout artifact is missing its raw text or target column.")
    stored_texts = _as_text_series(holdout[text_column])
    expected_texts = _as_text_series(split.holdout_features)
    if stored_texts.tolist() != expected_texts.tolist():
        raise ValidationError("Recomputed text holdout membership does not match the private FIT evidence.")
    if holdout[target_column].tolist() != split.holdout_target.tolist():
        raise ValidationError("Recomputed text holdout targets do not match the private FIT evidence.")
