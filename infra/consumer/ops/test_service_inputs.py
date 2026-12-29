"""Compare release inputs using Git, including changes skipped by a newer push."""
import json
import subprocess
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path

from service_inputs import changed


def git(*args):
    subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.org", *args],
                   check=True, capture_output=True)


def commit(path, content="fixture"):
    file = Path(path)
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_text(content)
    git("add", path)
    git("commit", "-qm", path)


class ReleaseInputs(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        git("init", "-q")
        git("commit", "--allow-empty", "-qm", "base")

    def expect(self, *services, base="HEAD~1"):
        actual = {s for s in ("api", "gateway") if changed(s, base, name="example")}
        self.assertEqual(actual, set(services))

    def test_release_units(self):
        for path, *services in [
            ("backend/tests/payment.mjs",),
            ("infra/consumer/README.md",),
            (".github/workflows/consumer-backend-ci.yml",),
            ("backend/drizzle/new.sql", "api"),
            ("infra/consumer/ops/target.py", "api"),
            ("infra/consumer/host/install.sh", "api"),
            ("backend/src/auth.ts", "api"),
            ("backend/src/edge.ts", "gateway"),
            ("backend/contract/index.ts", "api", "gateway"),
        ]:
            with self.subTest(path=path):
                commit(path)
                self.expect(*services)

    def test_a_later_push_does_not_hide_an_undeployed_change(self):
        commit("backend/src/server.ts")
        commit("analytics/consumer.sql")
        self.expect()
        self.expect("api", base="HEAD~2")

    def test_check_commands_and_runtime_inputs(self):
        path = "backend/package.json"
        commit(path, "{}")
        scripts = {}
        for command in ("check", "start", "build"):
            scripts[command] = "new"
            commit(path, json.dumps({"scripts": scripts}))
            if command == "check":
                self.expect()
            else:
                self.expect("api", "gateway")

    def test_inventory_filters_by_service(self):
        path = "infra/consumer/targets/example.json"
        commit(path, "{}")
        commit(path, '{"fc": {"cpu": 2}}')
        self.expect("gateway")
