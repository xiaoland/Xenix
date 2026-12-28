"""Exercise delivery failures without real cloud credentials or network traffic."""

import hashlib
import io
import json
import os
import tarfile
import unittest
from unittest.mock import MagicMock, call, patch

import deploy as cd
from deploy import FILES

SHA = "a" * 40
FILES_BY_NAME = {name: name.encode() for name in FILES}


def error(status):
    service = cd.oss.exceptions.ServiceError(
        status_code=status, code="NoSuchKey" if status == 404 else "AccessDenied",
        request_id="", message="", ec="", timestamp="", request_target="",
    )
    return cd.oss.exceptions.OperationError(name="GetObject", error=service)


@patch.dict(os.environ, DEPLOY_INSTANCE="test", DEPLOY_COMMAND="test")
class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.host = cd.Delivery.__new__(cd.Delivery)
        self.host.bucket, self.host.prefix, self.host.keys = "test", "actions/test/", set()
        self.host.store, self.host.vpc, self.host.ecs = MagicMock(), MagicMock(), MagicMock()
        self.read = self.host.store.get_object

    @patch.object(cd.time, "sleep")
    def test_waits_for_ack_without_redelivering_or_removing_package(self, sleep):
        ack = MagicMock()
        ack.body.read.return_value = b"ok-" + hashlib.sha256(b"bundle").hexdigest().encode()
        self.read.side_effect = [error(404), ack]
        self.host.host(b"bundle", "deploy")
        self.host.ecs.invoke_command.assert_called_once()
        sleep.assert_called_once_with(4)
        self.host.store.delete_object.assert_not_called()
        self.host.close()
        keys = {c.args[0].key for c in self.host.store.delete_object.call_args_list}
        keys.remove("actions/test/deploy.tgz")
        self.assertEqual(len(keys), 1)
        self.assertRegex(keys.pop(), r"^actions/test/deploy-[a-f0-9]{16}\.result$")

    def test_access_error_is_not_a_missing_receipt(self):
        self.read.side_effect = error(403)
        with self.assertRaises(cd.oss.exceptions.OperationError):
            self.host.host(b"bundle", "deploy")

    def test_rejects_mismatch_and_install_failure(self):
        for value, reason in ((b"ok-wrong", "receipt mismatch"), (b"failed-install", "failed-install")):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, reason):
                self.read.return_value.body.read.return_value = value
                self.host.host(b"bundle", "deploy")


class BundleTests(unittest.TestCase):
    def test_provider_text_and_codes_do_not_reach_public_logs(self):
        from contextlib import redirect_stderr, redirect_stdout

        error = RuntimeError("private-response.example")
        error.code = "PrivateProviderCode"
        log = io.StringIO()
        with patch.object(cd, "publish", side_effect=error), redirect_stderr(log), redirect_stdout(log):
            with self.assertRaises(SystemExit):
                cd.main()
        self.assertIn("Deployment failed", log.getvalue())
        self.assertNotIn(str(error), log.getvalue())
        self.assertNotIn(error.code, log.getvalue())


    def test_only_local_services_with_the_expected_revision_are_accepted(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as home, patch.object(cd, "ROOT", Path(home)), patch.dict(
            os.environ, GITHUB_REPOSITORY=cd.REPO, GITHUB_REF="refs/heads/" + cd.target["branch"], GITHUB_EVENT_NAME="push"
        ), patch.object(cd, "output", side_effect=lambda *a: SHA.encode() if "rev-parse" in a else b""):
            out = Path(home) / "backend/dist/services"
            out.mkdir(parents=True)
            for name in FILES:
                (out / name).write_bytes(f'process.env.XENIX_REVISION="{SHA[:16]}";'.encode())
            self.assertEqual(set(cd.local_bundle(SHA)), FILES)
            (out / "edge.mjs").write_text("stale")
            with self.assertRaisesRegex(RuntimeError, "Stale"):
                cd.local_bundle(SHA)
            with self.assertRaisesRegex(RuntimeError, "Wrong checkout"):
                cd.local_bundle("b" * 40)
            os.environ["GITHUB_EVENT_NAME"] = "pull_request"
            with self.assertRaisesRegex(RuntimeError, "Wrong event"):
                cd.local_bundle(SHA)


@patch.dict(os.environ, GITHUB_SHA=SHA)
class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(patch.object(cd, "Delivery")).return_value
        self.client.stage_gateway.return_value = "8"
        self.client.prefix = "actions/" + "e"*32 + "/"
        self.client.journal.pending.return_value = None
        self.pending = cd.Release(SHA, "c"*16, "7", "8", "actions/" + "f"*32 + "/")
        self.route = self.enterContext(patch.object(cd, "require_route"))
        self.enterContext(patch.object(cd, "gateway_revision", return_value="c"*16))
        self.active = self.enterContext(patch.object(cd, "active_version", return_value="7"))
        self.switch = self.enterContext(patch.object(cd, "switch"))
        self.enterContext(patch.object(cd, "local_bundle", return_value=FILES_BY_NAME))
        self.probe = self.enterContext(patch.object(cd, "probe"))
        self.output = self.enterContext(patch.object(cd, "output"))
        self.output.return_value = json.dumps({"object": {"sha": SHA}}).encode()

    def test_checks_both_services_and_cleans_up(self):
        self.active.side_effect = ["7", "7", "8"]
        cd.publish()
        self.assertEqual(self.probe.call_args_list,
                         [call(cd.API, SHA[:16]), call(cd.AI, SHA[:16]), call(cd.API, SHA[:16])])
        self.client.stage_gateway.assert_called_once_with(SHA, FILES_BY_NAME["edge.mjs"])
        self.switch.assert_called_once_with(self.client.fc, "8")
        self.client.close.assert_called_once()
        with tarfile.open(fileobj=io.BytesIO(self.client.host.call_args.args[0])) as bundle:
            self.assertEqual(bundle.extractfile("app/source-commit").read(), SHA.encode())
            self.assertIn("app/dist/jinshuju-reader.mjs", bundle.getnames())
            self.assertIn("reader-policy.mjs", bundle.getnames())
            self.assertIn("browser.mjs", bundle.getnames())
            unit = bundle.extractfile("xenix-jsj-viewer.service").read()
            self.assertIn((cd.target["readerDir"] + "/browser/browser.mjs").encode(), unit)
            self.assertNotIn(b"@@", unit)
            self.assertFalse(any(n.endswith((".key", ".pem")) or n == "backend.env" for n in bundle.getnames()))

    def test_upload_failure_leaves_both_services_alone(self):
        self.client.stage_gateway.side_effect = TimeoutError("transfer")
        with self.assertRaises(TimeoutError):
            cd.publish()
        self.client.host.assert_not_called()
        self.switch.assert_not_called()
        self.client.close.assert_called_once()

    def test_superseded_release_cannot_replace_active_services(self):
        self.output.return_value = json.dumps({"object": {"sha": "b" * 40}}).encode()
        with self.assertRaisesRegex(RuntimeError, "supersedes"):
            cd.publish()
        self.client.host.assert_not_called()
        self.client.stage_gateway.assert_not_called()
        self.switch.assert_not_called()

    def test_lost_response_after_switch_restores_previous_version(self):
        self.active.side_effect = ["7", "7", "8", "7"]
        self.switch.side_effect = [TimeoutError("lost switch response"), None]
        with self.assertRaises(TimeoutError):
            cd.publish()
        self.assertEqual(self.switch.call_args_list, [call(self.client.fc, "8"), call(self.client.fc, "7")])
        self.assertEqual([op.args[1] for op in self.client.host.call_args_list], ["deploy", "rollback"])

    def test_do_not_overwrite_a_newer_alias(self):
        self.active.side_effect = ["7", "9", "9"]
        with self.assertRaisesRegex(RuntimeError, "Unexpected alias"):
            cd.publish()
        self.switch.assert_not_called()
        self.assertEqual([op.args[1] for op in self.client.host.call_args_list], ["deploy"])
        self.client.journal.finish.assert_not_called()

    def test_bad_gateway_restores_previous_pair_without_reversing_migrations(self):
        self.active.side_effect = ["7", "7", "8", "8", "7"]
        self.probe.side_effect = [None, RuntimeError("gateway not ready"), None, None]
        with self.assertRaisesRegex(RuntimeError, "gateway not ready"):
            cd.publish()
        self.assertEqual(self.switch.call_args_list, [call(self.client.fc, "8"), call(self.client.fc, "7")])
        self.assertEqual([c.args[1] for c in self.client.host.call_args_list], ["deploy", "rollback"])
        with tarfile.open(fileobj=io.BytesIO(self.client.host.call_args.args[0])) as rollback:
            self.assertEqual(set(rollback.getnames()), {"apply.sh", "operation", "release-id"})
        self.client.close.assert_called_once()


    def test_ack_timeout_verifies_completion_without_reinstalling(self):
        self.active.side_effect = ["7", "7", "8"]
        self.client.host.side_effect = [TimeoutError(), None]
        cd.publish()
        self.assertEqual([op.args[1] for op in self.client.host.call_args_list], ["deploy", "verify"])
        self.client.journal.finish.assert_called_once()
        self.switch.assert_called_once_with(self.client.fc, "8")

    def test_timeout_before_install_finishes_restores_and_verifies_the_old_pair(self):
        self.client.host.side_effect = [TimeoutError(), RuntimeError("not installed"), None]
        self.active.side_effect = ["7", "7", "7"]
        with self.assertRaisesRegex(RuntimeError, "not installed"):
            cd.publish()
        self.assertEqual([op.args[1] for op in self.client.host.call_args_list], ["deploy", "verify", "rollback"])
        self.switch.assert_not_called()
        self.assertEqual(self.probe.call_args_list, [call(cd.AI, "c"*16), call(cd.API, "c"*16)])
        self.client.journal.finish.assert_called_once()

    def test_cancel_before_switch_restores_the_previous_host_before_another_publish(self):
        self.client.journal.pending.return_value = self.pending
        self.active.side_effect = ["7", "7", "7", "7", "7", "8"]
        cd.publish()
        self.assertEqual([op.args[1] for op in self.client.host.call_args_list], ["rollback", "deploy"])
        self.assertEqual(self.client.journal.finish.call_count, 2)

    def test_cancel_after_switch_adopts_healthy_pair_without_republishing(self):
        self.client.journal.pending.return_value = self.pending
        self.active.side_effect = ["8", "8"]
        cd.publish()
        self.client.stage_gateway.assert_not_called()
        self.client.host.assert_not_called()
        self.client.journal.finish.assert_called_once()

    def test_unverified_restoration_keeps_the_recovery_record(self):
        self.client.journal.pending.return_value = self.pending
        self.active.side_effect = ["7", "7", "7"]
        self.probe.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            cd.publish()
        self.client.journal.finish.assert_not_called()
        self.client.stage_gateway.assert_not_called()

    def test_misdirected_domain_stops_before_writing_latest(self):
        self.route.side_effect = ValueError("misrouted")
        with self.assertRaises(ValueError):
            cd.publish()
        self.client.stage_gateway.assert_not_called()
        self.client.host.assert_not_called()


class JournalTests(unittest.TestCase):
    def test_stored_release_is_recoverable_and_has_no_tickets(self):
        store = MagicMock()
        journal = cd.Journal(store, "bucket", "function")
        release = cd.Release(SHA, "f"*16, "1", "2", "actions/" + "d"*32 + "/")
        journal.begin(release)
        request = store.put_object.call_args.args[0]
        self.assertTrue(request.forbid_overwrite)
        self.assertEqual(set(json.loads(request.body)), {"commit", "before", "previous", "candidate", "prefix"})
        store.get_object.return_value.body.read.return_value = request.body
        self.assertEqual(journal.pending(), release)
        store.get_object.side_effect = error(403)
        with self.assertRaises(cd.oss.exceptions.OperationError):
            journal.pending()
        store.get_object.side_effect = error(404)
        self.assertIsNone(journal.pending())
        journal.finish()
        self.assertEqual(store.delete_object.call_args.args[0].key, request.key)


class TargetTests(unittest.TestCase):
    def test_login_worker_uses_the_selected_sender_and_domain(self):
        import target

        with patch.dict(target.target, mail="https://login.example.org/login", rehearsal=True,
                        mailWorker=dict(name="test-mail", sender="test@example.org")):
            cfg = target.mail_config()
            self.assertEqual(cfg["routes"], [dict(pattern="login.example.org", custom_domain=True)])
            self.assertEqual(cfg["vars"]["SENDER"], "test@example.org")
            self.assertEqual(cfg["vars"]["DELIVERY"], "restricted")
            self.assertEqual(cfg["send_email"][0]["allowed_sender_addresses"], ["test@example.org"])
            target.target.pop("inbox", None)
            target.target["rehearsal"] = False
            self.assertEqual(target.mail_config()["vars"]["DELIVERY"], "public")
            del target.target["mailWorker"]
            with self.assertRaises(ValueError):
                target.mail_config()

    def test_arbitrary_target_has_its_own_routing_and_no_rehearsal_credential(self):
        import target
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "targets").mkdir()
            cfg = dict(target.target, name="third", api="api", gateway="ai", zone="example.org",
                       rehearsal=False, readerDir="/opt/custom-reader", network="10.213", delivery={})
            cfg.pop("inbox", None)
            (base / "targets/third.json").write_text(json.dumps(cfg))
            with patch.object(target, "ROOT", base):
                self.assertEqual(target.read("third"), cfg)
                with self.assertRaises(ValueError):
                    target.read("../third")
            with patch.dict(vars(target), target=cfg, name=cfg["name"], api_domain="api.example.org",
                            api="https://api.example.org"):
                conf = target.render(cd.HOST / "nginx.conf")
                self.assertIn(b"server_name api.example.org", conf)
                self.assertIn(b"10.213.0.10", conf)
                self.assertIn(b"/opt/custom-reader", target.render(cd.HOST / "apply-ci.sh"))
                self.assertNotIn("SMS_RECIPIENT_NAMESPACE", target.settings())


if __name__ == "__main__":
    unittest.main()
