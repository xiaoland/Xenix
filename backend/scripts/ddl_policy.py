"""Keep business backfills out of the transaction that installs the schema."""
import json
from pathlib import Path

from pglast import parse_sql


def check_ddl(sql):
    for statement in parse_sql(sql):
        node = statement.stmt
        kind = type(node).__name__
        if kind in {"InsertStmt", "UpdateStmt", "DeleteStmt", "MergeStmt", "CopyStmt", "TruncateStmt",
                    "DoStmt", "TransactionStmt", "CreateTableAsStmt", "SelectStmt"}:
            raise ValueError(f"{kind}: run data changes and procedural scripts separately from schema migration")
        if kind == "IndexStmt" and node.concurrent:
            raise ValueError("Concurrent indexes need a separate non-transactional operation")


def check(folder):
    entries = json.loads((folder / "meta/_journal.json").read_text())["entries"]
    for row in entries:
        # The original wallet conversion combined schema and data. Its published SQL is immutable.
        if row["tag"] == "0001_consumer_credits":
            continue
        path = folder / (row["tag"] + ".sql")
        try:
            check_ddl(path.read_text())
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from error


if __name__ == "__main__":
    check(Path(__file__).resolve().parents[1] / "drizzle")
