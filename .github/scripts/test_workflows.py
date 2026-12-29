"""CI may verify a revision. Only CD may turn that revision into a deployment."""
from pathlib import Path
import unittest
import subprocess
import tempfile
from contextlib import chdir
from unittest.mock import patch, call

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
                self.assertEqual(service_revision.changed("api", "HEAD~1", name="fixture"), result)
            for path, api, gateway in (("backend/contract/index.ts", True, True),
                                       ("backend/src/edge.ts", False, True),
                                       ("backend/src/auth.ts", True, False),
                                       ("analytics/consumer.sql", False, False)):
                file = Path(path)
                file.parent.mkdir(exist_ok=True, parents=True)
                file.write_text("fixture")
                git("add", path)
                git("commit", "-qm", path)
                for service, expected in (("api", api), ("gateway", gateway)):
                    self.assertEqual(service_revision.changed(service, "HEAD~1", name="fixture"), expected)
            # A server revision followed by unrelated SQL is still missing from the live API.
            self.assertTrue(service_revision.changed("api", "HEAD~2", name="fixture"))

    def test_only_the_mailbox_secret_crosses_the_journey_boundary(self):
        caller = yaml.load((FOLDER / "consumer-backend-ci.yml").read_text(), Loader=yaml.BaseLoader)
        callee = yaml.load((FOLDER / "consumer-journey.yml").read_text(), Loader=yaml.BaseLoader)
        name = "CONSUMER_IMAP_PASSWORD"
        self.assertEqual(caller["jobs"]["journey"]["secrets"], {name: "${{ secrets.CONSUMER_IMAP_PASSWORD }}"})
        self.assertEqual(callee["on"]["workflow_call"]["secrets"][name]["required"], "true")
        self.assertIn("environment", callee["jobs"]["journey"])

    def test_each_target_has_its_own_release_and_rollback_boundary(self):
        action = (FOLDER.parent / "actions/prepare-service/action.yml").read_text()
        self.assertLess(action.index("await_workflow.py"), action.index("node scripts/bundle.mjs"))
        for slug, script, role in (("backend", "deploy.py", "DEPLOY_ROLE"),
                                   ("gateway", "deploy_gateway.py", "GATEWAY_DEPLOY_ROLE"),
                                   ("analytics", "deploy_analytics.py", "ANALYTICS_DEPLOY_ROLE")):
            source = (FOLDER / f"consumer-{slug}-cd.yml").read_text()
            self.assertLess(source.index("prepare-service"), source.index("configure-aliyun-credentials-action"))
            self.assertIn("ops/" + script, source)
            self.assertIn("vars." + role, source)
            self.assertEqual(source.count("python -B infra/consumer/ops/"), 1)
            if slug == "gateway":
                self.assertNotIn("DEPLOY_INSTANCE", source)
        self.assertNotIn("bundle.mjs", (FOLDER / "consumer-backend-ci.yml").read_text())

    @patch("service_revision.differs", return_value=False)
    @patch.dict("os.environ", REQUESTED="a"*40, GITHUB_SHA="a"*40)
    def test_journey_verifies_each_service_by_inputs(self, differs):
        service_revision.main("verify")
        self.assertEqual(differs.call_args_list, [call("api"), call("gateway")])

    def test_promotion_and_rehearsal_use_the_pr_head(self):
        def workflow(file):
            return yaml.load((FOLDER / file).read_text(), Loader=yaml.BaseLoader)
        live = workflow("native-ci.yml")["jobs"]["live"]
        self.assertEqual(live["env"]["CANDIDATE"], "${{ github.event.pull_request.head.sha }}")
        promote = workflow("version-promotion.yml")["jobs"]["promote"]
        commands = [step.get("run", "") for step in promote["steps"]]
        checks = next(command for command in commands if "await_workflow.py" in command)
        self.assertEqual(set(checks.split()[2:]), {"native-ci.yml", "consumer-backend-ci.yml"})
        self.assertLess(commands.index(checks), commands.index("bash .github/scripts/merge_promotion.sh"))
