"""The training and evaluation requests carry resolved names, even when admission used indexes."""

from __future__ import annotations

import pytest

from xenix.exceptions import ValidationError
from xenix.services.ml.contracts import DatasetSnapshotFact, FitTaskRequest, ManualTrainingPayload
from xenix.services.ml.evaluation_policy import EvaluationKind, get_default_policy
from xenix.services.ml.types import ColumnRoleKind, ModelRoleDefinition, ModelRoleSchema
from xenix.services.ml_service.column_binding import normalize_role_bindings, validate_role_columns


SCHEMA = ModelRoleSchema(
    roles=[
        ModelRoleDefinition(name="feature", kind=ColumnRoleKind.MANY_COLUMNS),
        ModelRoleDefinition(name="target", kind=ColumnRoleKind.SINGLE_COLUMN),
    ]
)


def test_worker_and_retained_contract_remember_selection_order_and_role_kind() -> None:
    names = ["price", "area", "sold"]
    roles = normalize_role_bindings(
        [{"role": "feature", "column_indexes": [1, 0]}, {"role": "target", "columns": ["sold"]}],
        train_role_schema=SCHEMA,
        inspection_column_names=names,
    )
    validate_role_columns(roles, names, stored=False)
    task = FitTaskRequest(
        task_id=1,
        project_id=2,
        dataset_id=3,
        dataset_source_path="rows.csv",
        dataset_snapshot=DatasetSnapshotFact(
            dataset_id=3, source_sha256="a" * 64, source_byte_size=10, schema_digest="b" * 64
        ),
        train_role_bindings=roles,
        evaluation_kind=EvaluationKind.CLASSIFICATION,
        evaluation_policy=get_default_policy(EvaluationKind.CLASSIFICATION),
        manual_training=ManualTrainingPayload(model_key="classification.logistic_regression"),
    )
    saved = task.model_dump(mode="json")["train_role_bindings"]
    assert saved[0] == {
        "role": "feature",
        "columns": ["area", "price"],
        "role_kind": "many_columns",
        "required": True,
        "metadata": {},
    }
    assert normalize_role_bindings(saved, train_role_schema=SCHEMA) == roles
    restored = FitTaskRequest.model_validate_json(task.model_dump_json())
    assert restored.required_column("target") == "sold"
    assert restored.optional_column("group") is None
    assert restored.columns_for("feature") == ["area", "price"]
    with pytest.raises(ValidationError, match="exactly one"):
        restored.optional_column("feature")
    with pytest.raises(ValidationError, match="Missing required"):
        restored.required_column("time")


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        ({"column_indexes": [True]}, "zero-based integer"),
        ({"column_indexes": [2]}, "outside"),
        ({"column_indexes": [0], "columns": ["x"]}, "not both"),
        ({"columns": ["x", " x "]}, "Duplicate columns"),
    ],
)
def test_invalid_selections_are_rejected_before_persistence(selection, message) -> None:
    with pytest.raises(ValidationError, match=message):
        normalize_role_bindings(
            [{"role": "feature", **selection}], train_role_schema=None, inspection_column_names=["x", "y"]
        )


def test_stored_roles_cannot_be_reinterpreted_as_indexes_or_reused_across_roles() -> None:
    with pytest.raises(ValidationError, match="only be resolved while creating"):
        normalize_role_bindings([{"role": "feature", "column_indexes": [1]}], train_role_schema=None)
    roles = normalize_role_bindings(
        [{"role": "feature", "columns": ["amount"]}, {"role": "target", "columns": ["amount"]}],
        train_role_schema=SCHEMA,
    )
    with pytest.raises(ValidationError, match="multiple roles"):
        validate_role_columns(roles, ["amount"], stored=True)
