"""CI may verify a revision. Only CD may turn that revision into a deployment."""
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml

from await_workflow import select
from journey_report import comparison, measurements, timeline
from release_versions import changed

FOLDER = Path(__file__).resolve().parents[1] / "workflows"


class WorkflowTests(unittest.TestCase):
    def test_report_compares_real_samples_without_inventing_missing_measurements(self):
        samples = measurements('{"event":"xenix.gateway","stage":"model","step":"first_output","durationMs":97}',
                               '{"charged":"0.125"}')
        self.assertEqual(samples["积分消耗"], 0.125)
        self.assertEqual(samples["first_output 均值 (ms)"], 97)
        rows = list(comparison(samples, {"revision": "previous", "values": {"积分消耗": 0.5}}))
        self.assertIn("| 积分消耗 | 0.125 | 0.5 |", rows)
        self.assertIn("| first_output 次数 | 1 | — |", rows)

    def test_failed_voice_reports_the_failure_without_a_ready_sample(self):
        samples = measurements('{"event":"xenix.gateway","stage":"voice","durationMs":591,'
                               '"speech":{"step":"finished","error":"model_failed"}}', '{"charged":0}')
        self.assertEqual(samples["voice.failed 均值 (ms)"], 591)
        self.assertNotIn("voice.ready 次数", samples)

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

    @patch("release_versions.version")
    def test_site_does_not_release_on_metadata_only_changes(self, version):
        version.side_effect = ["0.1.0", "0.1.0", "0.1.0", "0.2.0"]
        self.assertIsNone(changed("base", "head", "website/package.json"))
        self.assertEqual(changed("base", "head", "website/package.json"), "0.2.0")

    def test_workflow_boundaries(self):
        for file in sorted(FOLDER.glob("*.yml")):
            ci = file.stem.endswith("-ci")
            cd = file.stem.endswith("-cd") or "deploy-" in file.stem or file.stem == "consumer-mail"
            workflow = yaml.load(file.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
            for name, job in workflow["jobs"].items():
                with self.subTest(workflow=file.name, job=name):
                    if ci:
                        grants = job.get("permissions", workflow.get("permissions", {}))
                        self.assertNotEqual(grants, "write-all")
                        if isinstance(grants, dict):
                            for token in ("id-token", "contents"):
                                self.assertNotEqual(grants.get(token), "write")
                    for step in job.get("steps", []):
                        action, command = step.get("uses", ""), step.get("run", "")
                        if ci:
                            self.assertNotIn("create-github-app-token", action)
                            self.assertNotIn("configure-aliyun-credentials-action", action)
                            self.assertNotIn("wrangler deploy", command)
                            self.assertNotIn("infra/consumer/ops/deploy", command)
                        if cd:
                            self.assertNotIn("download-artifact", action)
                            self.assertNotIn("gh run download", command)
                            self.assertNotIn("/actions/artifacts/", command)

    def test_ledger_proxy_failure_and_desktop_warning_are_in_the_report(self):
        logs = ('WARNING xenix.consumer_gateway Gateway /v1/chat/completions status=503 request=abc\n'
                '{"event":"xenix.proxy","requestId":"abc","path":"/settle","status":502}\n'
                '{"event":"xenix.proxy","requestId":"-","path":"/gateway-config","status":200}')
        report = "\n".join(timeline(logs, '{"traceId":"ba7816bf8f01cfea414140de5dae2223","charged":0.1}'))
        self.assertIn("status=503", report)
        self.assertIn('      {"event": "xenix.proxy", "requestId": "abc", "path": "/settle", "status": 502', report)
        self.assertIn("/gateway-config", report)

    def test_failed_voice_survives_even_without_a_ledger_entry(self):
        logs = ('JOURNEY 登录成功\nXENIX-VOICE 1: text="销售收入"\n'
                '{"event":"xenix.gateway","traceId":"other","stage":"reserve"}\n'
                '{"event":"xenix.gateway","traceId":"no-row","speech":{"response":"未开通模型"}}')
        logs += '\n{"event":"xenix.backend","traceId":"no-row","detail":{"code":"InvalidTemplate"}}'
        report = "\n".join(timeline(logs, '{"traceId":"other","charged":0.6}'))
        for evidence in ("销售收入", "未开通模型", "InvalidTemplate", "no-row", "0.6"):
            self.assertIn(evidence, report)
        self.assertEqual(report.count("reserve"), 1)

    def test_journey_uses_job_local_services_and_its_own_credentials(self):
        caller = yaml.load((FOLDER / "consumer-backend-ci.yml").read_text(), Loader=yaml.BaseLoader)
        job = caller["jobs"]["journey"]
        self.assertIn("postgres", job["services"])
        self.assertIn("CONSUMER_JOURNEY_ENVIRONMENT", job["environment"])
        for deployment_input in ("XENIX_TARGET", "REHEARSAL_TARGET", "desktop_environment.py"):
            self.assertNotIn(deployment_input, str(job))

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
            if slug == "gateway":
                self.assertNotIn("DEPLOY_INSTANCE", source)
        self.assertNotIn("bundle.mjs", (FOLDER / "consumer-backend-ci.yml").read_text())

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
