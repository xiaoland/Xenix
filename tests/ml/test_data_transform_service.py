from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.exceptions import ValidationError
from xenix.services.data_transform import (
    DataQueryInput,
    DataTransformInput,
    DataQueryTransformService,
    DatasetSqlBinding,
)


def _make_service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DataQueryTransformService:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    return DataQueryTransformService(paths)


def _binding(source_path: Path) -> DatasetSqlBinding:
    return DatasetSqlBinding(
        alias="input",
        dataset_id=101,
        source_path=str(source_path.resolve()),
    )


def test_parquet_binding_queries_numeric_column(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    service = _make_service(monkeypatch, tmp_path)
    source = tmp_path / "nums.parquet"
    pd.DataFrame({"value": [1, 2]}).to_parquet(source)

    result = service.query(
        DataQueryInput(
            bindings=[_binding(source)],
            sql="SELECT SUM(value) AS total FROM input",
            limit=1,
        )
    )

    assert result.rows[0]["total"] == 3
    assert result.total_row_count == 1
    assert result.returned_row_count == 1


def test_xlsx_binding_queries_row_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    service = _make_service(monkeypatch, tmp_path)
    source = tmp_path / "rows.xlsx"
    pd.DataFrame({"label": ["a", "b"]}).to_excel(source, index=False)

    result = service.query(
        DataQueryInput(
            bindings=[_binding(source)],
            sql="SELECT COUNT(*) AS n FROM input",
            limit=1,
        )
    )

    assert result.rows[0]["n"] == 2


def test_csv_binding_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    service = _make_service(monkeypatch, tmp_path)
    source = tmp_path / "nums.csv"
    source.write_text("value\n1\n2\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="bindings support"):
        service.query(
            DataQueryInput(
                bindings=[_binding(source)],
                sql="SELECT SUM(value) AS total FROM input",
                limit=1,
            )
        )


def test_materialize_comparison_metrics_without_a_dummy_source_join(monkeypatch, tmp_path):
    service = _make_service(monkeypatch, tmp_path)
    source = tmp_path / "observations.parquet"
    pd.DataFrame({"value": [1, 2]}).to_parquet(source)
    before = source.read_bytes()
    sql = "SELECT * FROM (VALUES (2, 0.65), (3, 0.79)) AS metrics(segments, silhouette)"

    queried = service.query(DataQueryInput(bindings=[_binding(source)], sql=sql))
    result = service.transform(DataTransformInput(bindings=[_binding(source)], sql=sql, name="comparison"))

    assert queried.total_row_count == 2
    frame = pd.read_parquet(result.output_path)
    assert frame["segments"].tolist() == [row["segments"] for row in queried.rows]
    assert frame["silhouette"].astype(float).tolist() == pytest.approx([row["silhouette"] for row in queried.rows])
    assert result.validation_summary["referenced_bindings"] == []
    assert source.read_bytes() == before


@pytest.mark.parametrize("sql", [
    "CREATE TEMP TABLE totals AS SELECT SUM(value) AS total FROM input; SELECT total, ';' AS label FROM totals;",
    "SELECT 42; CREATE TEMP TABLE output AS SELECT SUM(value) AS total FROM input; SELECT total, ';' AS label FROM output;",
    "CREATE TEMP TABLE output AS SELECT SUM(value) AS total, ';' AS label FROM input;",
])
def test_transform_materializes_final_query_or_explicit_output(monkeypatch, tmp_path, sql):
    service = _make_service(monkeypatch, tmp_path)
    source = tmp_path / "source.parquet"
    pd.DataFrame({"value": [1, 2]}).to_parquet(source)
    before = source.read_bytes()
    result = service.transform(DataTransformInput(bindings=[_binding(source)], sql=sql, name="totals"))
    assert pd.read_parquet(result.output_path).to_dict("records") == [{"total": 3, "label": ";"}]
    assert result.row_count == 1
    assert result.validation_summary["result_selection"] == "final_query_or_output_relation"
    assert result.transform_report["bindings"] == [{"alias": "input", "dataset_id": 101}]
    assert result.transform_report["validation_summary"] == result.validation_summary
    assert source.read_bytes() == before


def test_query_and_transform_share_indexed_projection_but_only_query_limits_rows(app_paths, tmp_path):
    from xenix.services.preprocessing_worker import InlinePreprocessingWorkerRunner

    source = tmp_path / "columns.parquet"
    pd.DataFrame({"value": [2, 5, 3]}).to_parquet(source)
    binding = _binding(source)
    binding.alias = "  Items "
    service = DataQueryTransformService(app_paths, worker_runner=InlinePreprocessingWorkerRunner())
    sql = "SELECT c0 AS value FROM items ORDER BY c0;"
    query = service.query(DataQueryInput(sql=sql, bindings=[binding], limit=1, column_reference="indexes"))
    transform = service.transform(DataTransformInput(
        sql=sql, bindings=[binding], name="sorted", column_reference="indexes",
    ))
    assert query.truncated and query.returned_row_count == 1
    assert query.rows == [{"value": 2}]
    assert pd.read_parquet(transform.output_path)["value"].tolist() == [2, 3, 5]
    assert query.total_row_count == transform.row_count == 3
    assert query.validation_summary["bindings"] == transform.validation_summary["bindings"] == ["Items"]
    assert query.validation_summary["referenced_bindings"] == ["items"]
    assert query.validation_summary["read_only"] and query.validation_summary["single_statement"]
    assert not transform.validation_summary["read_only"] and not transform.validation_summary["single_statement"]
    assert transform.transform_report["sql"] == sql[:-1]
    assert binding.alias == "  Items "


def test_sql_planning_enforces_mode_and_binding_rules_before_execution(tmp_path):
    from xenix.services.dataset_sql import DatasetSqlPlanner

    source = tmp_path / "bound.parquet"
    source.touch()
    binding = _binding(source)
    planner = DatasetSqlPlanner()
    sql = "CREATE TEMP TABLE output AS SELECT * FROM input; SELECT * FROM output"
    with pytest.raises(ValidationError, match="unsupported statement"):
        planner.prepare(DataQueryInput(bindings=[binding], sql=sql))
    with pytest.raises(ValidationError, match="single statement"):
        planner.prepare(DataQueryInput(bindings=[binding], sql="SELECT 1; SELECT 2"))
    with pytest.raises(ValidationError, match="between 1 and 200"):
        planner.prepare(DataQueryInput(bindings=[binding], sql="SELECT 1", limit=201))
    with pytest.raises(ValidationError, match="TEMP TABLE"):
        planner.prepare(DataTransformInput(bindings=[binding], sql="CREATE TABLE output AS SELECT 1", name="sum"))
    for request in (
        DataQueryInput(bindings=[binding, binding], sql="SELECT 1"),
        DataTransformInput(bindings=[binding, binding], sql=sql, name="sum"),
    ):
        with pytest.raises(ValidationError, match="duplicated"):
            planner.prepare(request)


def test_agent_query_matrices_share_column_indexes_and_keep_nulls(app_paths, tmp_path):
    from xenix.services.agent.tool_results import query_table

    source = tmp_path / "observations.parquet"
    pd.DataFrame({"id": [1, 2], "label": [None, "second"]}).to_parquet(source)
    preview = DataQueryTransformService(app_paths).query(DataQueryInput(
        bindings=[_binding(source)], sql="SELECT label, id FROM input ORDER BY id", limit=1,
    ))
    result = query_table(preview)
    columns, rows = result["columns"], result["rows"]
    assert columns["_schema"] == {"name": 0, "type": 1, "index": 2}
    assert {name: index for name, _, index in columns["data"]} == rows["_schema"] == {"label": 0, "id": 1}
    assert rows["data"] == [[None, 1]]
    assert result["truncated"] and result["returned_row_count"] == 1 and result["total_row_count"] == 2


def test_duplicate_sql_aliases_are_addressed_by_the_returned_names(app_paths, tmp_path):
    from xenix.services.agent.tool_results import query_table

    source = tmp_path / "one.parquet"
    pd.DataFrame({"id": [1]}).to_parquet(source)
    preview = DataQueryTransformService(app_paths).query(DataQueryInput(
        bindings=[_binding(source)], sql="SELECT 1 AS amount, 2 AS amount FROM input",
    ))
    result = query_table(preview)
    names = [column["name"] for column in preview.columns]
    assert len(set(names)) == 2
    rows = result["rows"]
    assert [rows["data"][0][rows["_schema"][name]] for name in names] == [1, 2]
