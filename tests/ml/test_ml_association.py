from pathlib import Path

import pandas as pd
import pytest

from xenix.exceptions import ValidationError
from xenix.services.ml.contracts import (
    ApplyInputFile, ApplyModelPayload, ApplyTaskRequest, DatasetSnapshotFact,
    FitTaskRequest, ManualTrainingPayload,
)
from xenix.services.ml.evaluation import get_default_policy
from xenix.services.ml.models.association import ApyoriAssociationRulesService, MlxtendAssociationRulesService
from xenix.services.ml.types import EvaluationKind


@pytest.mark.parametrize("service", [ApyoriAssociationRulesService, MlxtendAssociationRulesService])
def test_association_rules_preserve_basket_row_numbers_across_files(tmp_path: Path, service) -> None:
    columns = ["item1", "item2"]
    training = tmp_path / "train.csv"
    pd.DataFrame([["A", "B"], ["A", "B"], ["A", "C"], [None, None]], columns=columns).to_csv(training, index=False)
    fitted = service.fit(
        FitTaskRequest(
            task_id=1, project_id=2, dataset_id=3, dataset_source_path=str(training),
            dataset_snapshot=DatasetSnapshotFact(
                dataset_id=3, source_sha256="1" * 64, source_byte_size=training.stat().st_size, schema_digest="2" * 64
            ),
            evaluation_kind=EvaluationKind.SUMMARY, evaluation_policy=get_default_policy(EvaluationKind.SUMMARY),
            train_role_bindings=[{"role": "item", "columns": columns}],
            manual_training=ManualTrainingPayload(model_key=service.key, params={"min_lift": 0.0}),
        ),
        tmp_path / "fit",
    )
    assert fitted.result_summary["transaction_count"] == 3
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    pd.DataFrame([[None, None], ["A", "A"], [" ", None], ["B", None]], columns=columns).to_csv(first, index=False)
    pd.DataFrame([["C", None], [None, None], ["A", None]], columns=columns).to_csv(second, index=False)
    request = ApplyTaskRequest(
        task_id=4, project_id=2, dataset_id=3, dataset_source_path=str(training),
        apply_model=ApplyModelPayload(
            trained_model_id=5, model_key=service.key, trained_model_artifact_path=fitted.model_artifact_path
        ),
        input_files=[ApplyInputFile(absolute_path=str(path), file_name=path.name, source_kind="file") for path in (first, second)],
    )
    result = service.apply(request, tmp_path / "apply")
    rows = pd.read_csv(result.output_file_path)[["source_file", "input_row_number", "input_items", "rank", "recommended_items"]]
    assert list(rows.itertuples(index=False, name=None)) == [
        ("first.csv", 2, "A", 1, "B"), ("first.csv", 2, "A", 2, "C"), ("first.csv", 4, "B", 1, "A"),
        ("second.csv", 1, "C", 1, "A"), ("second.csv", 3, "A", 1, "B"), ("second.csv", 3, "A", 2, "C"),
    ]
    pd.DataFrame([[None, None]], columns=columns).to_csv(first, index=False)
    with pytest.raises(ValidationError, match="at least one non-empty transaction"):
        service.apply(request, tmp_path / "empty")
