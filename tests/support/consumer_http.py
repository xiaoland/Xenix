"""Loopback-only HTTP fixture. Never connects to a real delivery channel or payment processor."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from typing import Any

from tests.support.paths import PROJECT_ROOT

EXAMPLES = json.loads((PROJECT_ROOT / "backend/contract/examples.json").read_text(encoding="utf-8"))
CHALLENGE = "/v1/auth/challenges"
VERIFY = CHALLENGE + "/{id}/verify"
CHAT = "/v1/chat/completions"
EMBED = "/v1/embeddings"


def sample(endpoint: str, name: str = "ok") -> Any:
    return deepcopy(EXAMPLES[endpoint][name]["body"])


@dataclass
class Call:
    method: str
    path: str
    headers: dict[str, str]
    data: Any


class Backend:
    def __init__(self):
        self.calls: list[Call] = []
        self.responses = defaultdict(deque)
        self.errors: list[str] = []
        self.url = ""

    def respond(self, method, path, data=None, *, status=200, wait: Event | None = None):
        self.responses[method, path].append((status, data, wait))

    def get(self, path: str, sample_name="ok", **updates) -> None:
        body = sample("GET " + path, sample_name)
        self.respond("GET", path, body | updates)

    def balance(self) -> None:
        self.get("/v1/me")
        self.get("/v1/wallet")


@contextmanager
def loopback() -> Iterator[Backend]:
    backend = Backend()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            headers = {key.lower(): value for key, value in self.headers.items()}
            backend.calls.append(Call(self.command, self.path, headers, json.loads(data) if data else None))
            key = self.command, self.path
            if not backend.responses[key]:
                backend.errors.append(f"Unexpected {self.command} {self.path}")
                self.send_error(404)
                return
            status, response, wait = backend.responses[key].popleft()
            if wait:
                wait.wait(5)
            if response is None:
                body = b""
            elif isinstance(response, bytes):
                body = response
            else:
                body = json.dumps(response).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream" if isinstance(response, bytes) else "application/json")
            self.send_header("Content-Length", str(len(body)))
            if "x-request-id" in headers:
                self.send_header("X-Request-ID", headers["x-request-id"])
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass  # Dialog disposed during an in-flight request.

        do_GET = do_POST = do_DELETE = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        backend.url = f"http://127.0.0.1:{server.server_port}"
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield backend
        finally:
            server.shutdown()
            worker.join()
        assert not backend.errors
        assert all(not requests for requests in backend.responses.values()), [
            key for key, requests in backend.responses.items() if requests
        ]
