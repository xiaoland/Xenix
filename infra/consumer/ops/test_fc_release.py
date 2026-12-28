"""Exercise version selection and archive contents without cloud access."""
import io
import unittest
import zipfile
from unittest.mock import MagicMock, patch

import fc_release as release
from alibabacloud_fc20230330 import models as fc


def version(name, number):
    return fc.Layer(
        version=number, acl="0", compatible_runtime=[release.RUNTIME],
        description=f"bin/{name} sha256:{release.BINARIES[name]['sha256']}",
    )


class RuntimeTests(unittest.TestCase):
    def test_unchanged_layers_reuse_matching_versions_without_downloading_binaries(self):
        client = MagicMock()
        first = version("node", 4)
        first.description = "different digest"
        client.list_layer_versions.side_effect = [
            MagicMock(body=fc.ListLayerVersionOutput(layers=[first], next_version=3)),
            MagicMock(body=fc.ListLayerVersionOutput(layers=[version("node", 3)])),
            MagicMock(body=fc.ListLayerVersionOutput(layers=[version("agentgateway", 9)])),
        ]
        upload = MagicMock()
        with patch.object(release, "layer_bundle", side_effect=AssertionError):
            layers = release.runtime_layers(client, "123", upload)
        self.assertTrue(layers[0].endswith("-node/versions/3"))
        self.assertTrue(layers[1].endswith("-agentgateway/versions/9"))
        client.create_layer_version.assert_not_called()
        upload.assert_not_called()

    def test_upgrade_one_binary_publishes_only_that_layer(self):
        client = MagicMock()
        client.create_layer_version.return_value.body = version("agentgateway", 2)
        with patch.object(release, "find_layer", side_effect=[version("node", 3), None]), \
             patch.object(release, "layer_bundle", return_value=b"binary") as build:
            refs = release.runtime_layers(client, "123", MagicMock())
        build.assert_called_once_with("agentgateway", release.BINARIES["agentgateway"])
        self.assertTrue(refs[1].endswith("-agentgateway/versions/2"))
        client.create_layer_version.assert_called_once()

    def test_layer_digest_and_execution_bits(self):
        with patch.object(release, "urlopen", return_value=io.BytesIO(b"not the pinned runtime")):
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                release.layer_bundle("agentgateway", release.BINARIES["agentgateway"])
        with zipfile.ZipFile(io.BytesIO(release.archive("bin/node", b"node", 0o755))) as layer:
            self.assertEqual(layer.getinfo("bin/node").external_attr >> 16 & 0o777, 0o755)

    def test_gateway_update_only_contains_the_entry_point(self):
        source = MagicMock(return_value=fc.InputCodeLocation(oss_bucket_name="example", oss_object_name="edge.zip"))
        body = release.gateway_input(b"entry point", ["node-ref", "gateway-ref"], source, "123")
        self.assertIsNone(body.code.zip_file)
        self.assertEqual(body.code.oss_object_name, "edge.zip")
        self.assertEqual(source.call_args.args[0], "edge")
        self.assertEqual(body.layers, ["node-ref", "gateway-ref"])
        self.assertEqual(body.custom_runtime_config.command, ["/opt/bin/node"])
        with zipfile.ZipFile(io.BytesIO(source.call_args.args[1])) as bundle:
            self.assertEqual(bundle.namelist(), ["edge.mjs"])
            self.assertEqual(bundle.read("edge.mjs"), b"entry point")

    def test_settings_update_cannot_promote_an_unrelated_draft_or_reset_size(self):
        live = fc.Function(cpu=1, memory_size=2048, environment_variables={"extra": "kept", "rotated": "old"})
        patch = release.settings_input(live, live, {"rotated": "new"})
        self.assertEqual(patch.to_map(), {"environmentVariables": {"extra": "kept", "rotated": "new"}})
        with self.assertRaises(RuntimeError):
            release.settings_input(live, fc.Function(cpu=2), {})

    def test_cac_uses_target_resources_and_excludes_concurrency_quota_from_the_patch(self):
        spec = dict(release.target["fc"], cpu=1, memoryMiB=2048, instanceConcurrency=13, timeoutSeconds=400)
        with patch.dict(release.target, fc=spec):
            patch_data = release.gateway_input(b"code", [], MagicMock(), "123")
        self.assertEqual((patch_data.cpu, patch_data.memory_size, patch_data.instance_concurrency, patch_data.timeout),
                         (1, 2048, 13, 400))
        self.assertEqual(patch_data.role, "acs:ram::123:role/" + spec["logRole"].lower())
        self.assertEqual(patch_data.log_config.project, spec["logProject"])
        self.assertTrue(patch_data.log_config.enable_request_metrics)
        self.assertTrue(patch_data.log_config.enable_instance_metrics)
        self.assertFalse(patch_data.log_config.enable_llm_metrics)

    def test_route_must_target_the_expected_alias_for_http_and_websocket(self):
        client = MagicMock()
        route = fc.PathConfig(function_name=release.FUNCTION, qualifier=release.ALIAS, methods=["GET", "POST"], path="/*")
        client.get_custom_domain.return_value.body.route_config.routes = [route]
        release.require_route(client)
        route.qualifier = "LATEST"
        with self.assertRaises(RuntimeError):
            release.require_route(client)

    def test_weighted_alias_is_not_silently_overwritten(self):
        client = MagicMock()
        client.get_alias.return_value.body = fc.Alias(version_id="4", additional_version_weight={"5": 0.1})
        with self.assertRaises(ValueError):
            release.active_version(client)
