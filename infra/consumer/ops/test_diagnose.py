import json
import unittest
from unittest.mock import patch

import diagnose


class DiagnosticTests(unittest.TestCase):
    def test_new_steps_and_diagnostic_fields_survive_without_fc_envelope(self):
        key = "a" * 32
        event = dict(event="xenix.gateway", traceId=key, revision="b" * 16, stage="settle",
                     status=200, durationMs=7, reason="账本连接重置", attempt=2)
        row = {"message": "FC prefix " + json.dumps(event), "headers": "secret"}
        self.assertEqual(list(diagnose.extract(row, key)), [dict(stage="settle", revision="b" * 16, status=200, durationMs=7, reason="账本连接重置", attempt=2)])
        self.assertEqual(list(diagnose.extract(row, "b" * 32)), [])
        self.assertEqual(next(diagnose.extract({"message": json.dumps(dict(event, stage="recovery"))}, key))["stage"], "recovery")

    def test_voice_errors_keep_the_provider_explanation_and_trace_context(self):
        key = "a" * 32
        speech = dict(step="http_rejected", task="task-id", providerRequestId="provider-id",
                      response="AccessDenied 模型不可用", status=403, frames=0)
        event = dict(event="xenix.gateway", traceId=key, revision="c" * 16, stage="voice",
                     status=403, durationMs=578, at="2026-12-30T02:00:00Z", speech=speech)
        rows = list(diagnose.extract({"message": json.dumps(event)}, key))
        self.assertEqual(rows[0]["speech"], speech)
        self.assertEqual(rows[0]["at"], event["at"])

    def test_interleaved_fc_messages_preserve_every_matching_stage(self):
        key = "a" * 32
        event = dict(event="xenix.gateway", traceId=key, revision="b" * 16, stage="reserve", status=200, durationMs=7)
        rows = [event, dict(event, traceId="c" * 32, stage="upstream"),
                dict(event, stage="provider-receipt"), dict(event, stage="settle")]
        row = {"message": "\n".join(map(json.dumps, rows))}
        self.assertEqual([e["stage"] for e in diagnose.extract(row, key)], ["reserve", "provider-receipt", "settle"])

    def test_backend_errors_retain_the_nested_cause_and_timestamp(self):
        row = dict(traceId="a" * 32, spanId="b" * 16, stage="recovery.job", __time__="12",
                   detail=json.dumps({"task": "wallet", "error": {"cause": {"code": "40P01"}}}))
        with patch.object(diagnose, "search", return_value=[row]):
            [event] = diagnose.backend_events(row["traceId"], 1)
        self.assertEqual(event["detail"]["error"]["cause"]["code"], "40P01")
        self.assertEqual(event["at"], "1970-01-01T00:00:12Z")

    def test_partial_search_is_not_reported_as_no_events(self):
        with patch.object(diagnose.subprocess, "run") as run:
            run.return_value.stdout = b'{"data":[],"meta":{"progress":"Incomplete"}}'
            with self.assertRaises(RuntimeError):
                diagnose.gateway_events("a" * 32, 1)

    def test_backend_search_only_returns_deduplicated_public_spans(self):
        key = "a" * 32
        event = dict(traceId=key, spanId="b" * 16, stage="ledger.settle", result="completed",
                     revision="d" * 16, credits="0.00123", durationMs="120", body="private")
        with patch.object(diagnose, "search", return_value=[event, event, dict(event, traceId="other")]):
            self.assertEqual(diagnose.backend_events(key, 2),
                             [dict(spanId="b" * 16, stage="ledger.settle", result="completed", revision="d" * 16, credits="0.00123", durationMs="120")])

    def test_logs_survive_missing_or_shared_span_ids(self):
        key = 'c' * 32
        row = dict(traceId=key, signal="log", origin="desktop", stage="desktop.http.failed", result="offline")
        linked = dict(row, spanId="b"*16)
        span = dict(linked, signal="trace", stage="desktop.http")
        with patch.object(diagnose, "search", return_value=[row, linked, span, span]):
            self.assertEqual([e["signal"] for e in diagnose.backend_events(key, 1)], ["log", "log", "trace"])
