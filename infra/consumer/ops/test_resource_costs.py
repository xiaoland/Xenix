import unittest
from unittest.mock import patch

import resource_costs as costs


class ResourceCosts(unittest.TestCase):
    def test_changes_only_apply_missing_or_changed_keys(self):
        expected = dict(Project="example", Environment="dev", Component="backup")
        current = {"acs:rm:rgId": "default", "owner": "other", "Project": "example"}
        self.assertEqual(costs.changes(current, expected, "ours", "default"),
                         (True, dict(Environment="dev", Component="backup")))
        current.update(expected, **{"acs:rm:rgId": "ours"})
        self.assertEqual(costs.changes(current, expected, "ours", "default"), (False, {}))
        for k in ("Project", "Environment", "acs:rm:rgId"):
            with self.subTest(field=k), self.assertRaises(ValueError):
                costs.changes({**current, k: "another"}, expected, "ours", "default")

    @patch.object(costs, "api")
    def test_only_primary_interface_system_disk_snapshots_and_known_commands(self, api):
        api.side_effect = [
            {"NetworkInterfaceSets": {"NetworkInterfaceSet": [
                {"Type": "Primary", "NetworkInterfaceId": "nic"}, {"Type": "Member"}]}},
            {"TotalCount": 101, "Snapshots": {"Snapshot": [
                {"SourceDiskId": "other", "SnapshotId": "foreign"}]}},
            {"TotalCount": 101, "Snapshots": {"Snapshot": [
                {"SourceDiskId": "ours", "SnapshotId": "daily"}]}},
        ]
        resources = [{"type": "alicloud_ecs_command", "instances": [{"attributes": {"id": "publish"}}]}]
        data = costs.related_resources({"id": "app", "system_disk_id": "ours"}, resources,
                                       {"region": "shared-region", "bucket": "desktop"})
        self.assertEqual([(kind, key) for _, kind, _, key, _, _ in data],
                         [("eni", "nic"), ("snapshot", "daily"), ("command", "publish"), ("bucket", "desktop")])
        self.assertEqual(api.call_args.kwargs["PageNumber"], 2)
