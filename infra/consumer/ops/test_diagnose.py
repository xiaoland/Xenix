import json
import unittest
from unittest.mock import patch

import diagnose


class DiagnosticTests(unittest.TestCase):
    def test_only_fixed_fields_survive_the_log_lookup(self):
        key = "a" * 32
        event = dict(event="xenix.gateway", traceId=key, revision="b" * 16, stage="settle",
                     status=200, durationMs=7, token="private", payload="sensitive")
        row = {"message": "FC prefix " + json.dumps(event), "headers": "secret"}
        self.assertEqual(list(diagnose.extract(row, key)), [dict(stage="settle", revision="b" * 16, status=200, durationMs=7)])
        self.assertEqual(list(diagnose.extract(row, "b" * 32)), [])
        self.assertEqual(list(diagnose.extract({"message": json.dumps(dict(event, stage="payload"))}, key)), [])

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
                             [dict(stage="ledger.settle", result="completed", revision="d" * 16, credits="0.00123", durationMs="120")])
