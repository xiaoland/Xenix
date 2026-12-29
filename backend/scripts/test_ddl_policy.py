from pathlib import Path
import unittest

from ddl_policy import check, check_ddl


class MigrationPolicy(unittest.TestCase):
    def test_project_migrations(self):
        check(Path(__file__).resolve().parents[1] / "drizzle")

    def test_schema_changes(self):
        check_ddl("create table t (id int); alter table t add column v int; create index i on t(v)")
        check_ddl("alter table t add column active bool not null default true")
        check_ddl("alter table t drop column v")

    def test_separate_operation(self):
        for sql in ("with x as (select 1) update t set v=1", "insert into t values (1)",
                    "do $$begin null; end$$", "delete from t", "select f()", "truncate t",
                    "create table t as select 1", "begin", "create index concurrently i on t(id)"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                check_ddl(sql)
