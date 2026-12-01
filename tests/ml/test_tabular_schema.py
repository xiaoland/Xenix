from pathlib import Path

import polars as pl
import pytest

from xenix.services.dataset_service import DatasetService, RegisterDatasetInput
from xenix.services.storage.models import DatasetSourceFormat
from xenix.services.tabular import load_pandas_frame_with_schema, load_tabular_schema, resolve_tabular_column_index


@pytest.mark.parametrize("source_format", [DatasetSourceFormat.CSV, DatasetSourceFormat.PARQUET])
def test_chained_positional_name_conflicts_preserve_values_and_provenance(
    tmp_path: Path, source_format: DatasetSourceFormat, storage, app_paths,
) -> None:
    if source_format is DatasetSourceFormat.CSV:
        path = tmp_path / "chain.csv"
        path.write_text(",COLUMN_1,column_2,Amount\n5,7,11,13\n", encoding="utf-8")
    else:
        path = tmp_path / "chain.parquet"
        pl.DataFrame({"Unnamed: 0": [5], "COLUMN_1": [7], "column_2": [11], "Amount": [13]}).write_parquet(path)

    loaded = load_pandas_frame_with_schema(path, source_format)
    assert loaded.schema == load_tabular_schema(path, source_format)
    assert [column.tool_name for column in loaded.schema.columns] == ["column_1", "column_2", "column_3", "Amount"]
    assert [column.source_name for column in loaded.schema.columns] == [None, "COLUMN_1", "column_2", "Amount"]
    datasets = DatasetService(storage.session_factory, app_paths)
    dataset = datasets.register_dataset(RegisterDatasetInput(source_path=str(path)))
    materialized = pl.read_parquet(dataset.source_path)
    assert materialized.columns == list(loaded.frame.columns)
    for index, expected in enumerate([5, 7, 11, 13]):
        name = resolve_tabular_column_index(loaded.schema, index)
        assert loaded.frame[name].tolist() == [expected]
        assert materialized[name].to_list() == [expected]
