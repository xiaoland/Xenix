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
        body = release.gateway_input(b"entry point", ["node-ref", "gateway-ref"], source)
        self.assertIsNone(body.code.zip_file)
        self.assertEqual(body.code.oss_object_name, "edge.zip")
        self.assertEqual(source.call_args.args[0], "edge")
        self.assertEqual(body.layers, ["node-ref", "gateway-ref"])
        self.assertEqual(body.custom_runtime_config.command, ["/opt/bin/node"])
        with zipfile.ZipFile(io.BytesIO(source.call_args.args[1])) as bundle:
            self.assertEqual(bundle.namelist(), ["edge.mjs"])
            self.assertEqual(bundle.read("edge.mjs"), b"entry point")

    def test_weighted_alias_is_not_silently_overwritten(self):
        client = MagicMock()
        client.get_alias.return_value.body = fc.Alias(version_id="4", additional_version_weight={"5": 0.1})
        with self.assertRaises(ValueError):
            release.active_version(client)
