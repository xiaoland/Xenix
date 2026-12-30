from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

monitor = runpy.run_path(str(Path(__file__).resolve().parents[1] / "host/operations/monitor.py"))


class MonitorTests(unittest.TestCase):
    def check_sample(self, expected, *, last=1000, result="success", state="activating"):
        sample = dict(ActiveState=state, Result=result, ExecMainExitTimestampMonotonic=0,
                      InactiveEnterTimestampMonotonic=last * 1_000_000)
        def systemctl(command, **options):
            return "\n".join(f"{key}={value}" for key, value in sample.items() if key in command)

        with patch("subprocess.check_output", systemctl), patch("time.monotonic", return_value=1060), patch("builtins.print") as log:
            self.assertEqual(monitor["healthy"]("xenix-jsj@settle", 360), expected)
            self.assertEqual(log.called, not expected)

    def test_running_oneshot_retains_previous_completion(self):
        self.check_sample(True)
        self.check_sample(True, state="inactive")

    def test_failed_missing_and_stale_checks_remain_unhealthy(self):
        self.check_sample(False, state="failed", result="exit-code")
        self.check_sample(False, last=0)
        self.check_sample(False, last=700)
