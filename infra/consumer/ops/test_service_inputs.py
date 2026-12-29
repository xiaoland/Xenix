import json
import unittest
from unittest.mock import patch

from service_inputs import changed


class ReleaseInputs(unittest.TestCase):
    def test_release_units(self):
        examples = [
            ("backend/src/auth.ts", True, False),
            ("backend/src/edge.ts", False, True),
            ("backend/contract/index.ts", True, True),
            ("backend/drizzle/new.sql", True, False),
            ("infra/consumer/ops/target.py", True, False),
            ("analytics/consumer.sql", False, False),
            ("backend/tests/new.mjs", False, False),
        ]
        for path, api, gateway in examples:
            with self.subTest(path=path), patch("service_inputs.subprocess.check_output", return_value=path.encode()):
                self.assertEqual(changed("api", "previous", name="example"), api)
                self.assertEqual(changed("gateway", "previous", name="example"), gateway)

    def test_same_paths_have_different_content(self):
        for key, expected in [("check", False), ("start", True), ("build", True)]:
            changes = [b"backend/package.json", b"{}", json.dumps({"scripts": {key: "new"}}).encode()]
            with patch("service_inputs.subprocess.check_output", side_effect=changes):
                self.assertEqual(changed("gateway", "previous", name="example"), expected)

    def test_inventory_filters_by_service(self):
        for service in ("gateway", "api"):
            changes = [b"infra/consumer/targets/example.json", b"{}", b'{"fc": {"cpu": 2}}']
            with patch("service_inputs.subprocess.check_output", side_effect=changes):
                self.assertEqual(changed(service, "previous", name="example"), service == "gateway")
