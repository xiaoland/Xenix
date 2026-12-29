"""Classify new migrations with PostgreSQL's parser. Business data changes belong in backfills."""
from pathlib import Path
from pglast import parse_sql
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
# Existing migrations are checksummed and immutable. Never rewrite them to conform to later policy.
BASELINE = "0011_retire_signup_invitation"
SAFE = {"CreateStmt", "CreateEnumStmt", "CreateSeqStmt", "CreateSchemaStmt", "CommentStmt"}
ADDITIVE = {"AT_AddColumn", "AT_AddConstraint", "AT_ColumnDefault", "AT_DropNotNull", "AT_ValidateConstraint"}


def review(sql):
    reasons = set()
    for parsed in parse_sql(sql):
        stmt = parsed.stmt
        kind = type(stmt).__name__
        if kind in SAFE:
            continue
        if kind in {"InsertStmt", "UpdateStmt", "DeleteStmt", "MergeStmt", "CopyStmt", "TruncateStmt",
                    "DoStmt", "TransactionStmt", "CreateTableAsStmt", "SelectStmt"}:
            raise ValueError(f"{kind}: keep data changes, procedural scripts and transaction control out of migrations")
        if kind == "AlterTableStmt":
            for action in stmt.cmds:
                op = action.subtype.name
                if op not in ADDITIVE:
                    reasons.add(op)
                if op == "AT_AddColumn":
                    constraints = {c.contype.name for c in action.def_.constraints or ()}
                    if "CONSTR_NOTNULL" in constraints and "CONSTR_DEFAULT" not in constraints:
                        reasons.add("required column without default")
        elif kind == "IndexStmt" and stmt.concurrent:
            raise ValueError("Concurrent indexes need a separate non-transactional operation")
        else:
            reasons.add(kind)
    return reasons


def check(folder):
    entries = json.loads((folder/"meta/_journal.json").read_text())["entries"]
    start = [e["tag"] for e in entries].index(BASELINE) + 1
    for row in entries[start:]:
        path = folder / (row["tag"] + ".sql")
        reasons = review(path.read_text())
        if not reasons:
            continue
        # A contract step must document its compatibility window, lock budget and forward repair.
        note = ROOT / "migration-reviews" / (path.stem + ".json")
        evidence = json.loads(note.read_text()) if note.exists() else {}
        if (evidence.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest()
                or any(not isinstance(evidence.get(k), str) or not evidence[k].strip()
                       for k in ("compatibility", "locking", "forwardRepair"))):
            raise ValueError(f"{path.name}: {sorted(reasons)} require a matching migration review in {note}")


if __name__ == "__main__":
    check(ROOT / "drizzle")
