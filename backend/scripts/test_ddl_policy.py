from pathlib import Path
import unittest

from ddl_policy import check, review


class MigrationPolicy(unittest.TestCase):
    def test_project_migrations(self):
        check(Path(__file__).resolve().parents[1] / "drizzle")

    def test_additive(self):
        self.assertFalse(review("create table t (id int); alter table t add column v int;"))
        self.assertFalse(review("alter table t add column active bool not null default true"))

    def test_review(self):
        for sql in ("alter table t drop column x", "drop table t", "alter table t add column v int not null",
                    "alter table t alter x type text", "create index i on t(x)"):
            with self.subTest(sql=sql):
                self.assertTrue(review(sql))

    def test_separate_operation(self):
        for sql in ("with x as (select 1) update t set v=1", "insert into t values (1)",
                    "do $$begin null; end$$", "delete from t", "select f()", "truncate t",
                    "create table t as select 1", "begin", "create index concurrently i on t(id)"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                review(sql)
