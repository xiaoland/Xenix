"""CI may verify a revision. Only CD may turn that revision into a deployment."""
from pathlib import Path
import unittest
import subprocess
import tempfile
from contextlib import chdir
from unittest.mock import patch

import yaml

from await_workflow import select
from release_versions import changed
import service_revision

FOLDER = Path(__file__).resolve().parents[1] / "workflows"


class WorkflowTests(unittest.TestCase):
    def test_ci_run_must_belong_to_the_right_repository_branch_event_and_revision(self):
        target = dict(repository="example/project", path=".github/workflows/gate.yml",
                      event="push", branch="next", sha="1" * 40)
        run = dict(id=13, path=target["path"], head_branch="next", head_sha=target["sha"],
                   head_repository={"full_name": target["repository"]}, event="push")
        for key, value in [("event", "pull_request"), ("head_sha", "2" * 40), ("head_branch", "other"),
                           ("path", "different.yml"), ("head_repository", {"full_name": "fork/project"})]:
            other = dict(run, id=14)
            other[key] = value
            self.assertIsNone(select([other], **target))
            self.assertEqual(select([run, other], **target)["id"], 13)
        self.assertEqual(select([run, dict(run, id=15)], **target)["id"], 15)

    @patch("release_versions.version")
    def test_version_changes_are_component_local(self, version):
        version.side_effect = ["1.0.0", "1.0.0", "0.8.0", "0.8.1"]
        self.assertIsNone(changed("base", "head", "pyproject.toml"))
        self.assertEqual(changed("base", "head", "backend/package.json"), "0.8.1")

    def test_workflow_boundaries(self):
        for file in sorted(FOLDER.glob("*.yml")):
            with self.subTest(file=file.name):
                raw = file.read_text(encoding="utf-8")
                workflow = yaml.load(raw, Loader=yaml.BaseLoader)
                for job in workflow["jobs"].values():
                    for step in job.get("steps", []):
                        self.assertNotIn("\n", step.get("run", "").strip(), "Move script bodies out of workflows")
                if file.stem.endswith("-ci") or file.stem == "consumer-journey":
                    for capability in ["id-token: write", "contents: write", "DEPLOY_ROLE",
                                       "create-github-app-token", "wrangler deploy", "ops/deploy.py"]:
                        self.assertNotIn(capability, raw)
                if file.stem.endswith("-cd") or "deploy-" in file.stem or file.stem == "consumer-mail":
                    for action in ["download-artifact", "gh run download", "/actions/artifacts/"]:
                        self.assertNotIn(action, raw)

    def test_docs_and_checks_do_not_redeploy_the_gateway(self):
        with tempfile.TemporaryDirectory() as temp, chdir(temp):
            def git(*args):
                subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.org", *args],
                               check=True, capture_output=True)
            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "base")
            for path, result in (("backend/tests/payment.mjs", False), ("infra/consumer/README.md", False),
                                 (".github/workflows/consumer-backend-ci.yml", False),
                                 ("backend/src/server.ts", True), ("infra/consumer/host/install.sh", True)):
                file = Path(path)
                file.parent.mkdir(exist_ok=True, parents=True)
                file.write_text("fixture")
                git("add", path)
                git("commit", "-qm", path)
                self.assertEqual(service_revision.changed("HEAD~1"), result)

    def test_only_the_mailbox_secret_crosses_the_journey_boundary(self):
        caller = yaml.load((FOLDER / "consumer-backend-ci.yml").read_text(), Loader=yaml.BaseLoader)
        callee = yaml.load((FOLDER / "consumer-journey.yml").read_text(), Loader=yaml.BaseLoader)
        name = "CONSUMER_IMAP_PASSWORD"
        self.assertEqual(caller["jobs"]["journey"]["secrets"], {name: "${{ secrets.CONSUMER_IMAP_PASSWORD }}"})
        self.assertEqual(callee["on"]["workflow_call"]["secrets"][name]["required"], "true")
        self.assertIn("environment", callee["jobs"]["journey"])

    def test_backend_builds_locally_before_receiving_cloud_credentials(self):
        source = (FOLDER / "consumer-backend-cd.yml").read_text(encoding="utf-8")
        positions = [source.index(part) for part in ("await_workflow.py", "install --frozen-lockfile",
                     "node scripts/bundle.mjs", "configure-aliyun-credentials-action", "ops/deploy.py")]
        self.assertEqual(positions, sorted(positions))
        checks = (FOLDER / "consumer-backend-ci.yml").read_text(encoding="utf-8")
        self.assertNotIn("upload-artifact", checks)
        self.assertNotIn("bundle.mjs", checks)
