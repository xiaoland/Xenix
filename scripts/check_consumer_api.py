"""Exercise generated requests and decoders against Hono's HTTP integration fixtures."""

import json
import subprocess
import sys
from pathlib import Path
from typing import get_type_hints
from urllib.parse import parse_qsl, urlsplit

from pydantic import TypeAdapter

if (_src := str(Path(__file__).resolve().parents[1] / "src")) not in sys.path:
    sys.path.insert(0, _src)

from xenix.consumer_api import models, operations

ROOT = Path(__file__).resolve().parents[1]


def check_sample(method, path, operation, sample):
    body = json.dumps(sample["body"]).encode() if sample["status"] != 204 else b""
    status = sample["status"]
    response = operation["responses"][str(status)]
    response_headers = response.get("headers", {})
    if response_headers.get("X-Request-ID", {}).get("required") or "echoedRequestId" in sample:
        assert "X-Request-ID" in response_headers
        request = sample["request"]
        assert sample["echoedRequestId"] == (
            request.get("params", {}).get("requestId") or request["headers"]["x-request-id"]
        )
    if "Retry-After" in response_headers or "retryAfter" in sample:
        assert "Retry-After" in response_headers and sample["retryAfter"] >= 1
    if status >= 400:
        problem = models.ErrorResponse.model_validate_json(body, strict=True)
        assert sample["contentType"] == "application/problem+json" and sample["contentType"] in response["content"]
        assert problem.status == status
        assert problem.type in response["x-problem-types"]
        return

    fixture = sample["request"]
    headers = {key.lower(): value for key, value in fixture.get("headers", {}).items() if key.lower() != "authorization"}
    params = fixture.get("params", {})
    query = fixture.get("query", {})
    kwargs = {key.replace("-", "_").replace("requestId", "request_id"): value
              for key, value in (headers | params | query).items()}
    streaming = sample.get("contentType") == "text/event-stream"
    build = getattr(operations, ("stream_" if streaming else "") + operation["operationId"])
    if "body" in fixture:
        expected = TypeAdapter(get_type_hints(build)["body"])
        kwargs["body"] = expected.validate_python(fixture["body"], strict=True)
    call = build(**kwargs)
    url = urlsplit(call.path)
    assert (call.method, url.path) == (method.upper(), path.format(**params))
    assert dict(parse_qsl(url.query, keep_blank_values=True)) == query
    assert call.headers == headers
    assert (json.loads(call.body) if call.body else None) == fixture.get("body")
    if streaming:
        assert isinstance(call, operations.EventStream)
        TypeAdapter(list[call.event_schema]).validate_json(body, strict=True)
    else:
        call.parse(status, body)


def main():
    spec = json.loads(subprocess.check_output(
        ["node", "--experimental-strip-types", "backend/scripts/export-openapi.mjs"], cwd=ROOT,
    ))
    examples = json.loads((ROOT / "backend/contract/examples.json").read_text(encoding="utf-8"))
    count = 0
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            key = f"{method.upper()} {path}"
            samples = examples[key]
            expected = {int(code) for code in operation["responses"] if code.startswith("2")}
            assert expected <= {s["status"] for s in samples.values()}, f"Missing success example: {key}"
            for label, sample in samples.items():
                try:
                    check_sample(method, path, operation, sample)
                except Exception as error:
                    error.add_note(f"Client contract mismatch in {key} ({label})")
                    raise
                count += 1
    print(f"Desktop API validated against {count} HTTP examples.")


if __name__ == "__main__":
    main()
