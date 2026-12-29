"""Exercise delivery failures without real cloud credentials or network traffic."""

import hashlib
import io
import json
import os
import tarfile
import unittest
from unittest.mock import MagicMock, call, patch

import deploy as cd
import transfer
import deploy_gateway as gw
import host_transfer
from release_journal import HostRelease, GatewayRelease, Journal
FILES = {k+".mjs" for k in transfer.BUILD["entrypoints"]["api"]}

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
        self.host = cd.HostDelivery.__new__(cd.HostDelivery)
        self.host.bucket, self.host.prefix, self.host.keys = "test", "actions/test/", set()
        self.host.store, self.host.vpc, self.host.ecs = MagicMock(), MagicMock(), MagicMock()
        self.read = self.host.store.get_object

    @patch.object(host_transfer.time, "sleep")
    def test_waits_for_ack_without_redelivering_or_removing_package(self, sleep):
        ack = MagicMock()
        ack.body.read.return_value = b"ok-" + hashlib.sha256(b"bundle").hexdigest().encode()
        self.read.side_effect = [error(404), ack]
        self.host.host(b"bundle", "deploy")
        self.host.ecs.invoke_command.assert_called_once()
        sleep.assert_called_once_with(4)
        self.host.store.delete_object.assert_not_called()
        self.host.__exit__()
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
        with patch.object(transfer, "check_checkout", side_effect=error), patch.dict(os.environ, GITHUB_SHA=SHA), redirect_stderr(log), redirect_stdout(log):
            with self.assertRaises(SystemExit):
                transfer.run(cd.publish)
        self.assertIn("Deployment failed", log.getvalue())
        self.assertNotIn(str(error), log.getvalue())
        self.assertNotIn(error.code, log.getvalue())


    def test_only_local_services_with_the_expected_revision_are_accepted(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as home, patch.object(transfer, "ROOT", Path(home)), patch.dict(
            os.environ, GITHUB_REPOSITORY=transfer.REPO, GITHUB_REF="refs/heads/" + transfer.target["branch"], GITHUB_EVENT_NAME="push"
        ), patch.object(transfer, "output", side_effect=lambda *a: SHA.encode() if "rev-parse" in a else b""):
            out = Path(home) / "backend/dist/services"
            out.mkdir(parents=True)
            for name in FILES:
                (out / name).write_bytes(f'process.env.XENIX_REVISION="{SHA[:16]}";'.encode())
            self.assertEqual(set(transfer.local_bundle("api", SHA)), FILES)
            (out / "server.mjs").write_text("stale")
            with self.assertRaisesRegex(RuntimeError, "Stale"):
                transfer.local_bundle("api", SHA)
            with self.assertRaisesRegex(RuntimeError, "Wrong checkout"):
                transfer.check_checkout("b" * 40)
            os.environ["GITHUB_EVENT_NAME"] = "pull_request"
            with self.assertRaisesRegex(RuntimeError, "Wrong event"):
                transfer.check_checkout(SHA)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.delivery = MagicMock()
        self.release = HostRelease(SHA, 'b'*16, 'actions/api/'+'c'*32+'/')
        self.delivery.journal.pending.return_value = self.release
        self.probe = self.enterContext(patch.object(cd, "probe"))
        self.package = cd.host_package(SHA, FILES_BY_NAME, "deploy")

    def test_host_bundle_is_independent(self):
        with tarfile.open(fileobj=io.BytesIO(self.package)) as bundle:
            self.assertEqual(bundle.extractfile("app/source-commit").read(), SHA.encode())
            self.assertIn("app/dist/jinshuju-reader.mjs", bundle.getnames())
            self.assertIn("reader-policy.mjs", bundle.getnames())
            self.assertNotIn("analytics.sql", bundle.getnames())
            self.assertNotIn("app/dist/edge.mjs", bundle.getnames())
            self.assertFalse(any(n.endswith((".key", ".pem")) or n == "backend.env" for n in bundle.getnames()))

    def test_missing_ack_verifies_under_the_install_lock(self):
        self.delivery.host.side_effect = [TimeoutError(), None]
        cd.activate(self.delivery, self.release, self.package)
        self.assertEqual([op.args[1] for op in self.delivery.host.call_args_list], ["deploy", "verify"])
        self.delivery.journal.finish.assert_called_once_with(SHA[:16])

    def test_recover_after_cancellation_does_not_rerun_migrations(self):
        self.assertEqual(cd.reconcile(self.delivery), SHA)
        self.assertEqual(self.delivery.host.call_args.args[1], "verify")
        self.delivery.journal.finish.assert_called_once_with(SHA[:16])

    def test_failed_candidate_restores_only_previous_host(self):
        self.probe.side_effect = [TimeoutError(), None]
        cd.reconcile(self.delivery)
        self.assertEqual([op.args[1] for op in self.delivery.host.call_args_list], ["verify", "rollback"])
        self.delivery.journal.finish.assert_called_once_with(self.release.before)
        with tarfile.open(fileobj=io.BytesIO(self.delivery.host.call_args.args[0])) as bundle:
            self.assertEqual(set(bundle.getnames()), {"apply.sh", "operation", "release-id"})

    def test_unverified_restore_keeps_journal(self):
        self.probe.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            cd.activate(self.delivery, self.release, self.package)
        self.delivery.journal.finish.assert_not_called()


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.delivery = MagicMock()
        self.release = GatewayRelease(SHA, "b"*16, "7", "8")
        self.delivery.journal.pending.return_value = self.release
        self.enterContext(patch.object(gw, "require_head"))
        self.active = self.enterContext(patch.object(gw, "active_version"))
        self.route = self.enterContext(patch.object(gw, "require_route"))
        self.switch = self.enterContext(patch.object(gw, "switch"))
        self.probe = self.enterContext(patch.object(gw, "probe"))

    def test_stable_candidate_after_interruption_is_adopted(self):
        self.active.return_value = "8"
        self.assertEqual(gw.reconcile(self.delivery), SHA)
        self.switch.assert_not_called()

    def test_lost_response_restores_only_gateway(self):
        self.active.side_effect = ["7", "8", "7"]
        self.switch.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            gw.activate(self.delivery, self.release)
        self.assertEqual(self.switch.call_args_list, [call(self.delivery.fc, "8"), call(self.delivery.fc, "7")])
        self.delivery.host.assert_not_called()
        self.delivery.journal.finish.assert_called_once_with(self.release.before)

    def test_other_alias_is_not_overwritten(self):
        self.active.return_value = "9"
        with self.assertRaisesRegex(RuntimeError, "Unrelated alias"):
            gw.activate(self.delivery, self.release)
        self.switch.assert_not_called()
        self.delivery.journal.finish.assert_not_called()

    def test_invalid_route_stops_before_writing_latest(self):
        self.route.side_effect = ValueError()
        with patch.object(gw, "GatewayDelivery") as delivery, self.assertRaises(ValueError):
            gw.publish(SHA)
        delivery.return_value.__enter__.return_value.stage_gateway.assert_not_called()

    def test_bad_probe_restores_previous_alias(self):
        self.active.side_effect = ["7", "8", "8", "7"]
        self.probe.side_effect = [RuntimeError(), None]
        with self.assertRaises(RuntimeError):
            gw.activate(self.delivery, self.release)
        self.switch.assert_called_with(self.delivery.fc, "7")
        self.delivery.journal.finish.assert_called_once_with(self.release.before)


class JournalTests(unittest.TestCase):
    def test_stored_release_is_recoverable_and_has_no_tickets(self):
        store = MagicMock()
        journal = Journal(store, "bucket", "function")
        release = GatewayRelease(SHA, "f"*16, "1", "2")
        journal.begin(release)
        request = store.put_object.call_args.args[0]
        self.assertTrue(request.forbid_overwrite)
        self.assertEqual(set(json.loads(request.body)), {"commit", "before", "previous", "candidate"})
        store.get_object.return_value.body.read.return_value = request.body
        self.assertEqual(journal.pending(GatewayRelease), release)
        store.get_object.side_effect = error(403)
        with self.assertRaises(cd.oss.exceptions.OperationError):
            journal.pending(GatewayRelease)
        store.get_object.side_effect = error(404)
        self.assertIsNone(journal.pending(GatewayRelease))
        journal.finish(SHA[:16])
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
