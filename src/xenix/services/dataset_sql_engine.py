"""本地 SQL 执行。只依赖已经解析的绑定，不调度子进程、不登记数据集。"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

import duckdb
import pandas as pd

from ..config import AppPaths
from ..exceptions import ValidationError
from ..observability import record_counter, record_histogram, start_span
from .dataset_sql_contracts import (
    ColumnReferenceMode,
    DataQueryInput,
    DataQueryResult,
    DatasetSqlBinding,
    DataTransformInput,
    DataTransformResult,
    SqlColumn,
    TransformReport,
)
from .dataset_inspection import detect_source_format
from .dataset_sql import DatasetSqlPlan, DatasetSqlPlanner
from .storage.models import DatasetSourceFormat
from .tabular import (
    TabularSchema,
    apply_tabular_schema,
    load_tabular_schema,
    load_tabular_frame,
    resolve_tabular_schema_for_loaded_frame,
    tabular_schema_tool_names,
)


class DatasetSqlEngine:
    """两种操作均为单次执行创建独立的内存库，在当前进程核对输入文件和 SQL。"""

    @contextmanager
    def _connection(self, plan: DatasetSqlPlan, temp_dir: Path) -> Iterator[duckdb.DuckDBPyConnection]:
        with duckdb.connect(database=":memory:") as connection:
            self._register_bindings(
                connection, plan.bindings, temp_dir=temp_dir, column_reference=plan.column_reference,
            )
            yield connection

    def query(self, input_data: DataQueryInput) -> DataQueryResult:
        started_at = perf_counter()
        with start_span("data.query"):
            plan = DatasetSqlPlanner().prepare(input_data)
            with tempfile.TemporaryDirectory() as temp_dir, self._connection(plan, Path(temp_dir)) as connection:
                total_row_count = int(
                    connection.execute(
                        f"SELECT COUNT(*) AS total_rows FROM ({plan.sql}) AS xenix_query_result_count"
                    ).fetchone()[0]
                )
                frame = connection.execute(
                    f"SELECT * FROM ({plan.sql}) AS xenix_query_result LIMIT {input_data.limit}"
                ).fetchdf()
            rows = self._records(frame)
            result = DataQueryResult(
                rows=rows,
                columns=self._columns(frame),
                returned_row_count=len(rows),
                total_row_count=total_row_count,
                limit=input_data.limit,
                truncated=total_row_count > len(rows),
                validation_summary=plan.validation,
            )
            self._record_operation("data.query", "succeeded", started_at)
            return result

    def transform(self, input_data: DataTransformInput, paths: AppPaths) -> DataTransformResult:
        started_at = perf_counter()
        with start_span("data.transform"):
            plan = DatasetSqlPlanner().prepare(input_data)
            output_dir = paths.temp / "datasets" / "transformed"
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = output_dir / f"{self._slug(input_data.name.strip())}-{uuid4().hex[:12]}.parquet"
            with tempfile.TemporaryDirectory() as temp_dir:
                temp_output_path = Path(temp_dir) / "transform-output.parquet"
                with self._connection(plan, Path(temp_dir)) as connection:
                    statements = connection.extract_statements(plan.sql)
                    for statement in statements[:-1]:
                        connection.execute(statement)
                    final = statements[-1]
                    if final.type == duckdb.StatementType.SELECT:
                        connection.execute(f"CREATE OR REPLACE TEMP TABLE output AS {final.query}")
                    else:
                        connection.execute(final)
                    try:
                        columns = self._output_columns(connection)
                        row_count = self._output_row_count(connection)
                        connection.execute(
                            "COPY (SELECT * FROM output) TO ? (FORMAT PARQUET)",
                            [str(temp_output_path)],
                        )
                    except duckdb.CatalogException as exc:
                        raise ValidationError(
                            "Transform SQL must end in a SELECT query or leave a relation named output."
                        ) from exc
                self._validate_transform_output(temp_output_path)
                shutil.move(temp_output_path, output_path)
            transform_report: TransformReport = {
                "row_count": row_count,
                "columns": columns,
                "sql": plan.sql,
                "bindings": [
                    {"alias": binding.alias, "dataset_id": binding.dataset_id}
                    for binding in plan.bindings
                ],
                "validation_summary": plan.validation,
            }
            result = DataTransformResult(
                output_path=str(output_path.resolve()),
                row_count=row_count,
                columns=columns,
                validation_summary=plan.validation,
                transform_report=transform_report,
            )
            self._record_operation("data.transform", "succeeded", started_at)
            return result

    def _output_columns(self, connection) -> list[SqlColumn]:
        frame = connection.execute("SELECT * FROM output LIMIT 1").fetchdf()
        return self._columns(frame)

    def _output_row_count(self, connection) -> int:
        return int(connection.execute("SELECT COUNT(*) FROM output").fetchone()[0])

    def _validate_transform_output(self, output_path: Path) -> None:
        frame = load_tabular_frame(output_path, DatasetSourceFormat.PARQUET)
        if frame.width == 0:
            raise ValidationError("Transform output must contain at least one column.")

    def _record_operation(self, operation: str, status: str, started_at: float) -> None:
        attributes = {"data.operation": operation, "status": status}
        record_counter("xenix.data.operation.count", attributes=attributes)
        record_histogram(
            "xenix.data.operation.duration",
            (perf_counter() - started_at) * 1000,
            attributes=attributes,
            unit="ms",
        )

    def _register_bindings(
        self,
        connection,
        bindings: list[DatasetSqlBinding],
        *,
        temp_dir: Path,
        column_reference: ColumnReferenceMode,
    ) -> None:
        if column_reference == "names":
            for binding in bindings:
                self._register_binding(connection, binding, relation_name=binding.alias, temp_dir=temp_dir)
            return

        relation_aliases = {binding.alias.lower() for binding in bindings}
        for binding in bindings:
            source_relation = self._temporary_source_relation_name(relation_aliases)
            relation_aliases.add(source_relation.lower())
            schema = self._register_binding(
                connection,
                binding,
                relation_name=source_relation,
                temp_dir=temp_dir,
            )
            self._create_indexed_binding_view(connection, binding.alias, source_relation, schema)

    def _register_binding(
        self,
        connection,
        binding: DatasetSqlBinding,
        *,
        relation_name: str,
        temp_dir: Path,
    ) -> TabularSchema:
        path = Path(binding.source_path)
        source_format = detect_source_format(path)
        if source_format is DatasetSourceFormat.PARQUET:
            return self._register_parquet_binding(connection, relation_name, path)
        if source_format in {DatasetSourceFormat.XLSX, DatasetSourceFormat.XLS}:
            return self._register_excel_binding(
                connection,
                relation_name,
                path,
                source_format,
                temp_dir=temp_dir,
            )
        raise ValidationError(
            "SQL dataset bindings support .parquet, .xlsx, and .xls source files only."
        )

    def _register_parquet_binding(
        self,
        connection,
        relation_name: str,
        path: Path,
    ) -> TabularSchema:
        source_query = f"read_parquet({self._sql_string(str(path))})"
        schema = load_tabular_schema(path, DatasetSourceFormat.PARQUET)
        if not schema.columns:
            raise ValidationError(f"Dataset binding alias '{relation_name}' has no visible columns.")
        source_identifier = self._sql_identifier(relation_name)
        projection = ", ".join(
            f"source.{self._sql_identifier(column.loader_name or column.source_name or column.tool_name)} "
            f"AS {self._sql_identifier(column.tool_name)}"
            for column in schema.columns
        )
        connection.execute(
            f"CREATE TEMP VIEW {source_identifier} AS "
            f"SELECT {projection} FROM {source_query} AS source",
        )
        return schema

    def _register_excel_binding(
        self,
        connection,
        relation_name: str,
        path: Path,
        source_format: DatasetSourceFormat,
        *,
        temp_dir: Path,
    ) -> TabularSchema:
        frame = load_tabular_frame(path, source_format)
        schema = resolve_tabular_schema_for_loaded_frame(path, source_format, frame)
        frame = apply_tabular_schema(frame, schema)
        csv_path = temp_dir / f"{relation_name}.csv"
        frame.write_csv(csv_path)
        connection.execute(
            f"CREATE TEMP TABLE {self._sql_identifier(relation_name)} AS "
            f"SELECT * FROM read_csv({self._sql_string(str(csv_path))}, header=true, all_varchar=true)",
        )
        return schema

    def _create_indexed_binding_view(
        self,
        connection,
        alias: str,
        source_relation: str,
        schema: TabularSchema,
    ) -> None:
        source_identifier = self._sql_identifier(source_relation)
        source_columns = tabular_schema_tool_names(schema)
        if not source_columns:
            raise ValidationError(f"Dataset binding alias '{alias}' has no visible columns.")
        projection = ", ".join(
            f"{source_identifier}.{self._sql_identifier(column)} AS c{index}"
            for index, column in enumerate(source_columns)
        )
        connection.execute(
            f"CREATE TEMP VIEW {self._sql_identifier(alias)} AS "
            f"SELECT {projection} FROM {source_identifier}"
        )

    def _temporary_source_relation_name(self, occupied_aliases: set[str]) -> str:
        while True:
            candidate = f"__xenix_sql_source_{uuid4().hex}"
            if candidate.lower() not in occupied_aliases:
                return candidate

    def _columns(self, frame: pd.DataFrame) -> list[SqlColumn]:
        return [{"name": str(column), "type": str(dtype)} for column, dtype in frame.dtypes.items()]

    def _records(self, frame: pd.DataFrame) -> list[dict[str, Any]]:
        cleaned = frame.astype(object).where(pd.notna(frame), None)
        return json.loads(cleaned.to_json(orient="records", date_format="iso"))

    def _slug(self, value: str) -> str:
        normalized = "".join(char.lower() if char.isalnum() else "-" for char in value).strip("-")
        return normalized or "dataset"

    def _sql_string(self, value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def _sql_identifier(self, value: str) -> str:
        return '"' + value.replace('"', '""') + '"'
