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


class SignalTests(unittest.TestCase):
    def test_sdk_http_success_links_request_and_parent(self):
        span = dict(name="GET /v1/orders/:id", traceId="a"*32, spanId="b"*16, parentSpanId="c"*16,
                    startTimeUnixNano="1000000", endTimeUnixNano="3500000", attributes=[
                        dict(key="http.route", value=dict(stringValue="/v1/orders/:id")),
                        dict(key="http.response.status_code", value=dict(intValue="200")),
                        dict(key="xenix.request", value=dict(stringValue="d"*32))])
        message = dict(resourceSpans=[dict(scopeSpans=[dict(spans=[span])])])
        _, fields = next(monitor["measurements"](message))
        self.assertEqual(fields["traceId"], "d"*32)
        self.assertEqual(fields["otelTraceId"], "a"*32)
        self.assertEqual(fields["parentSpanId"], "c"*16)
        self.assertEqual(fields["durationMs"], 2.5)
        self.assertEqual(fields["httpStatus"], "200")
        self.assertEqual(fields["route"], "/v1/orders/:id")
        self.assertEqual(fields["stage"], "http.server")

    def test_desktop_measurements_keep_histogram_buckets_and_source(self):
        import json
        histogram = dict(name="duration", histogram=dict(dataPoints=[
            dict(timeUnixNano="2000000", count="4", bucketCounts=["1","3"], explicitBounds=[10])]))
        message = dict(resourceMetrics=[dict(scopeMetrics=[dict(metrics=[histogram])])])
        _, fields = next(monitor["measurements"](message, True))
        self.assertEqual(fields["origin"], "desktop")
        self.assertEqual(json.loads(fields["detail"])["bucketCounts"], ["1","3"])

    def test_desktop_log_keeps_request_key_without_active_span(self):
        logged = dict(body=dict(stringValue="desktop.http.failed"), attributes=[
            dict(key="xenix.request", value=dict(stringValue="d"*32)),
            dict(key="code", value=dict(stringValue="offline"))])
        message = dict(resourceLogs=[dict(scopeLogs=[dict(logRecords=[logged])])])
        _, fields = next(monitor["measurements"](message, True))
        self.assertEqual(fields["traceId"], "d"*32)
        self.assertEqual(fields["result"], "offline")
        self.assertEqual(fields["signal"], "log")

    def test_only_backend_decodes_billing_fields(self):
        import json
        span = dict(name="gateway.upstream", traceId="a"*32, spanId="b"*16,
                    startTimeUnixNano="0", endTimeUnixNano="1", attributes=[
                        dict(key="xenix.detail", value=dict(stringValue=json.dumps({
                            "operation": "voice", "cost": "0.02", "usage": {"audioSeconds": 3}})))])
        message = dict(resourceSpans=[dict(scopeSpans=[dict(spans=[span])])])
        _, fields = next(monitor["measurements"](message))
        self.assertEqual((fields["operation"], fields["cost"], fields["audioSeconds"]), ("voice", "0.02", 3))
        _, desktop = next(monitor["measurements"](message, True))
        self.assertNotIn("cost", desktop)
        self.assertEqual(desktop["origin"], "desktop")
