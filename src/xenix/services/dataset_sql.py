"""在运行 SQL 的进程里一次解析绑定、语句规则与可审计的校验结果。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..exceptions import ValidationError
from .dataset_sql_contracts import ColumnReferenceMode, DataQueryInput, DatasetSqlBinding, DataTransformInput, SqlValidation


_MAX_SQL_LENGTH = 20_000
_MAX_QUERY_LIMIT = 200
_ALIAS_RESERVED_WORDS = {
    "all",
    "and",
    "as",
    "by",
    "case",
    "delete",
    "from",
    "group",
    "insert",
    "join",
    "limit",
    "on",
    "or",
    "order",
    "select",
    "set",
    "update",
    "where",
    "with",
}
_DISALLOWED_KEYWORDS = {
    "alter",
    "attach",
    "call",
    "checkpoint",
    "copy",
    "create",
    "delete",
    "detach",
    "drop",
    "export",
    "force",
    "import",
    "insert",
    "install",
    "load",
    "merge",
    "pragma",
    "reset",
    "set",
    "truncate",
    "update",
    "vacuum",
}
_TEMPORARY_WRITES = {"create", "insert", "update", "delete"}
_TRANSFORM_DISALLOWED_KEYWORDS = _DISALLOWED_KEYWORDS - _TEMPORARY_WRITES
_DISALLOWED_FUNCTIONS = {
    "arrow_scan",
    "delta_scan",
    "excel_scan",
    "glob",
    "iceberg_scan",
    "json_scan",
    "mysql_scan",
    "parquet_scan",
    "postgres_scan",
    "read_blob",
    "read_csv",
    "read_csv_auto",
    "read_json",
    "read_json_auto",
    "read_ndjson",
    "read_parquet",
    "read_text",
    "read_xlsx",
    "sqlite_scan",
}

@dataclass(frozen=True)
class _SqlToken:
    kind: str
    value: str

    @property
    def lower(self) -> str:
        return self.value.lower()


@dataclass(frozen=True)
class DatasetSqlPlan:
    """仅在本进程有效，使用已解析的绝对路径和规范化别名执行 SQL。"""

    sql: str
    bindings: list[DatasetSqlBinding]
    column_reference: ColumnReferenceMode
    validation: SqlValidation


class DatasetSqlPlanner:
    def prepare(self, request: DataQueryInput | DataTransformInput) -> DatasetSqlPlan:
        bindings = self._validate_bindings(request.bindings)
        sql = request.sql.strip()
        if not sql:
            raise ValidationError("SQL cannot be empty.")
        if len(sql) > _MAX_SQL_LENGTH:
            raise ValidationError(f"SQL cannot exceed {_MAX_SQL_LENGTH} characters.")
        tokens = self._tokens(sql)
        words = [token.lower for token in tokens if token.kind == "word"]
        query = isinstance(request, DataQueryInput)
        if not words:
            subject = "a SELECT or WITH statement" if query else "a transformation statement"
            raise ValidationError(f"SQL must contain {subject}.")
        first = words[0]
        if query:
            if first in _DISALLOWED_KEYWORDS:
                raise ValidationError(f"SQL contains unsupported statement keyword: {first}.")
            if first not in {"select", "with"}:
                raise ValidationError("SQL must start with SELECT or WITH.")
            if any(token.value == ";" for token in tokens[:-1]):
                raise ValidationError("SQL must be a single statement.")
        elif first not in {"select", "with"} | _TEMPORARY_WRITES:
            raise ValidationError("SQL must start with SELECT, WITH, CREATE TEMP, INSERT, UPDATE, or DELETE.")

        forbidden = _DISALLOWED_KEYWORDS if query else _TRANSFORM_DISALLOWED_KEYWORDS
        disallowed = forbidden.intersection(words)
        if disallowed:
            raise ValidationError(f"SQL contains unsupported statement keyword: {min(disallowed)}.")
        self._validate_no_file_authority(tokens)
        aliases = [binding.alias for binding in bindings]
        summary: SqlValidation = {
            "statement": first,
            "read_only": query,
            "single_statement": query,
            "bindings": aliases,
            "referenced_bindings": sorted(set(words).intersection(alias.lower() for alias in aliases)),
        }
        if isinstance(request, DataQueryInput):
            if not 1 <= request.limit <= _MAX_QUERY_LIMIT:
                raise ValidationError(f"Query limit must be between 1 and {_MAX_QUERY_LIMIT}.")
        else:
            self._validate_temporary_creates(tokens)
            if not request.name.strip():
                raise ValidationError("Transform output name cannot be empty.")
            summary["result_selection"] = "final_query_or_output_relation"
        while sql.endswith(";"):
            sql = sql[:-1].rstrip()
        return DatasetSqlPlan(sql, bindings, request.column_reference, summary)

    def _validate_bindings(self, bindings: list[DatasetSqlBinding]) -> list[DatasetSqlBinding]:
        normalized: list[DatasetSqlBinding] = []
        seen_aliases: set[str] = set()
        for binding in bindings:
            source_path = Path(binding.source_path).expanduser()
            if not source_path.is_absolute():
                raise ValidationError("Dataset source path must be absolute.")
            if not source_path.exists() or not source_path.is_file():
                raise ValidationError("Dataset source path must point to an existing file.")
            alias = self._normalize_alias(binding.alias)
            lowered = alias.lower()
            if lowered in seen_aliases:
                raise ValidationError(f"Dataset binding alias '{alias}' is duplicated.")
            seen_aliases.add(lowered)
            normalized.append(
                DatasetSqlBinding(
                    alias=alias,
                    dataset_id=binding.dataset_id,
                    source_path=str(source_path.resolve()),
                )
            )
        # No bindings is valid: data.sample generates rows with range() and random(); file reads stay blocked.
        return normalized

    def _normalize_alias(self, alias: str) -> str:
        normalized = alias.strip()
        if not normalized:
            raise ValidationError("Dataset binding alias cannot be empty.")
        if normalized.lower() in _ALIAS_RESERVED_WORDS:
            raise ValidationError(f"Dataset binding alias '{normalized}' is reserved.")
        first = normalized[0]
        if not (first.isalpha() or first == "_"):
            raise ValidationError("Dataset binding alias must start with a letter or underscore.")
        if not all(char.isalnum() or char == "_" for char in normalized):
            raise ValidationError("Dataset binding alias must contain only letters, numbers, and underscores.")
        return normalized

    def _previous_word(self, tokens: list[_SqlToken], index: int) -> str | None:
        for token in reversed(tokens[:index]):
            if token.kind == "word":
                return token.lower
        return None

    def _validate_no_file_authority(self, tokens: list[_SqlToken]) -> None:
        for index, token in enumerate(tokens):
            if token.kind == "word" and token.lower in _DISALLOWED_FUNCTIONS:
                next_token = tokens[index + 1] if index + 1 < len(tokens) else None
                if next_token is None or next_token.value == "(":
                    raise ValidationError(f"SQL cannot call DuckDB file scan function '{token.value}'.")
            if token.kind == "string" and self._previous_word(tokens, index) in {"from", "join"}:
                raise ValidationError("SQL cannot read direct file paths; use registered dataset bindings.")

    def _validate_temporary_creates(self, tokens: list[_SqlToken]) -> None:
        for index, token in enumerate(tokens):
            if token.kind != "word" or token.lower != "create":
                continue
            next_words: list[str] = []
            for candidate in tokens[index + 1 :]:
                if candidate.value == ";":
                    break
                if candidate.kind == "word":
                    next_words.append(candidate.lower)
                if len(next_words) >= 4:
                    break
            if "table" not in next_words and "view" not in next_words:
                raise ValidationError("SQL CREATE statements must create TEMP TABLE or TEMP VIEW.")
            if "temp" not in next_words and "temporary" not in next_words:
                raise ValidationError("SQL CREATE statements must create TEMP TABLE or TEMP VIEW.")

    def _tokens(self, sql: str) -> list[_SqlToken]:
        tokens: list[_SqlToken] = []
        index = 0
        while index < len(sql):
            char = sql[index]
            next_char = sql[index + 1] if index + 1 < len(sql) else ""
            if char.isspace():
                index += 1
                continue
            if char == "-" and next_char == "-":
                index = self._consume_line_comment(sql, index + 2)
                continue
            if char == "/" and next_char == "*":
                index = self._consume_block_comment(sql, index + 2)
                continue
            if char == "'":
                value, index = self._consume_quoted(sql, index, "'")
                tokens.append(_SqlToken("string", value))
                continue
            if char in {'"', "`"}:
                value, index = self._consume_quoted(sql, index, char)
                tokens.append(_SqlToken("identifier", value))
                continue
            if char.isalpha() or char == "_":
                start = index
                index += 1
                while index < len(sql) and (sql[index].isalnum() or sql[index] == "_"):
                    index += 1
                tokens.append(_SqlToken("word", sql[start:index]))
                continue
            if char in "();,.":
                tokens.append(_SqlToken("symbol", char))
            index += 1
        return tokens

    def _consume_line_comment(self, sql: str, index: int) -> int:
        while index < len(sql) and sql[index] not in {"\n", "\r"}:
            index += 1
        return index

    def _consume_block_comment(self, sql: str, index: int) -> int:
        while index + 1 < len(sql):
            if sql[index] == "*" and sql[index + 1] == "/":
                return index + 2
            index += 1
        raise ValidationError("SQL block comment is not closed.")

    def _consume_quoted(self, sql: str, index: int, quote: str) -> tuple[str, int]:
        start = index
        index += 1
        while index < len(sql):
            if sql[index] == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    index += 2
                    continue
                return sql[start : index + 1], index + 1
            index += 1
        raise ValidationError("SQL quoted value is not closed.")
