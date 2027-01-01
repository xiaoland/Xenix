"""Account session and model configuration for the consumer desktop edition."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from importlib import import_module
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from opentelemetry import propagate, trace
from pydantic import ValidationError as InvalidResponse
from PySide6.QtCore import QObject, QSysInfo, QUrl, Signal, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .build_info import CONSUMER_NOTICE
from .consumer_api import models
from .consumer_api import operations as api
from .consumer_credentials import Credential, CredentialStore


LOGGER = logging.getLogger(__name__)
CONSUMER_API_ENV = "XENIX_CONSUMER_API_URL"
CONSUMER_GATEWAY_ENV = "XENIX_CONSUMER_GATEWAY_URL"
LOCAL_CONSUMER_API = "http://127.0.0.1:8788"


def normalize_consumer_url(value: str) -> str:
    parsed = urlsplit(value)
    localhost = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
        or not (parsed.scheme == "https" or (localhost and parsed.scheme == "http"))
    ):
        raise ValueError(f"{CONSUMER_API_ENV} must be HTTPS or a loopback HTTP URL.")
    return value.rstrip("/")


def consumer_api_url() -> str:
    try:
        build_info = import_module("xenix._generated_build_info")
    except ModuleNotFoundError as exc:
        if exc.name != "xenix._generated_build_info":
            raise
        return normalize_consumer_url(os.environ.get(CONSUMER_API_ENV, LOCAL_CONSUMER_API))
    return normalize_consumer_url(build_info.CONSUMER_API_URL)


def consumer_gateway_url(api_url: str) -> str:
    """Never let an environment override redirect a packaged account's bearer token."""
    try:
        build_info = import_module("xenix._generated_build_info")
    except ModuleNotFoundError as exc:
        if exc.name != "xenix._generated_build_info":
            raise
        return normalize_consumer_url(os.environ.get(CONSUMER_GATEWAY_ENV) or api_url)
    return normalize_consumer_url(getattr(build_info, "CONSUMER_GATEWAY_URL", None) or api_url)


@dataclass
class GatewayCredentials:
    lock: Lock = field(default_factory=Lock)
    refreshed: models.GatewayAccess | None = field(default=None, repr=False)


@dataclass
class AccountSession:
    account: models.MeResponse = field(repr=False)
    token: str = field(repr=False)
    gateway: GatewayCredentials = field(default_factory=GatewayCredentials, repr=False, compare=False)


def response_error(exc: ValueError) -> object:
    if isinstance(exc, InvalidResponse):
        return exc.errors(include_input=False, include_url=False, include_context=False)
    return str(exc)


def error_code(status: int, data: bytes) -> str:
    try:
        return models.ErrorResponse.model_validate_json(data).type.rsplit("/", 1)[-1]
    except InvalidResponse:
        return "session_invalid" if status == 401 else "service_unavailable"


class ConsumerSession(QObject):
    """Own authentication on the GUI thread. Workers can invalidate only their own token."""

    changed = Signal()
    wallet_updated = Signal(float)
    models_changed = Signal()
    signed_out = Signal()
    invalidated = Signal(str)

    def __init__(
        self, api_url: str, credentials: CredentialStore | None = None, *, gateway_url: str | None = None
    ) -> None:
        super().__init__()
        self.api_url = normalize_consumer_url(api_url)
        # The only implemented WeChat login provider is the loopback development double.
        self.wechat_login = urlsplit(self.api_url).hostname in {"localhost", "127.0.0.1", "::1"}
        self.gateway_url = normalize_consumer_url(gateway_url) if gateway_url else self.api_url
        machine = bytes(QSysInfo.machineUniqueId().data())
        self.device = sha256(b"xenix:" + self.api_url.encode() + b":" + machine).hexdigest() if machine else ""
        self.credentials = credentials
        self.active: AccountSession | None = None
        self.notice = ""
        self.restoring = False
        self._generation = 0
        self._network: QNetworkAccessManager | None = None
        self._pending: set[QNetworkReply] = set()
        self.checkout_keys: dict[tuple[str, str], str] = {}
        self.invalidated.connect(self.invalidate)

    def send[T](
        self,
        operation: api.Request[T],
        success: Callable[[T], None],
        failure: Callable[[str], None],
        *,
        token: str | None = None,
        timeout_ms: int = 15_000,
    ) -> QNetworkReply:
        """Send one JSON or empty response through Qt. The model gateway consumes EventStream."""
        if self._network is None:
            self._network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(self.api_url + operation.path))
        started = monotonic()
        request_id = operation.headers.get("x-request-id") or uuid4().hex
        request.setRawHeader(b"X-Request-ID", request_id.encode())
        span = trace.get_tracer("xenix").start_span("desktop.http", kind=trace.SpanKind.CLIENT)
        request_trace = sha256(request_id.encode()).hexdigest()[:32]
        span.set_attribute("xenix.request", request_trace)
        span.set_attribute("http.request.method", operation.method)
        carrier: dict[str, str] = {}
        propagate.inject(carrier, context=trace.set_span_in_context(span))
        for name, value in carrier.items():
            request.setRawHeader(name.encode(), value.encode())
        request.setTransferTimeout(timeout_ms)
        if CONSUMER_NOTICE and (operation.path.endswith("/verify") or operation.path == "/v1/orders"):
            request.setRawHeader(b"X-Xenix-Notice", CONSUMER_NOTICE.encode("ascii"))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if token is None:
            token = self.active.token if self.active else ""
        for key, value in operation.headers.items():
            request.setRawHeader(key.encode(), value.encode())
        if self.device and (token or operation.path.startswith("/v1/auth/challenges")):
            request.setRawHeader(b"X-Xenix-Device", self.device.encode("ascii"))
        if token:
            request.setRawHeader(b"Authorization", f"Bearer {token}".encode())
        if operation.body is not None:
            request.setRawHeader(b"Content-Type", b"application/json")
        reply = self._network.sendCustomRequest(request, operation.method.encode(), operation.body or b"")
        self._pending.add(reply)
        generation = self._generation

        def finished() -> None:
            self._pending.discard(reply)
            reply.deleteLater()
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            cancelled = generation != self._generation or reply.error() == QNetworkReply.NetworkError.OperationCanceledError
            if status:
                span.set_attribute("http.response.status_code", int(status))
            if cancelled:
                span.set_attribute("xenix.result", "cancelled")
            elif not status or status >= 400:
                span.set_status(trace.StatusCode.ERROR)
            span.end()
            if cancelled:
                return
            def failed(code: str, reason: object) -> None:
                LOGGER.warning(
                    "Consumer HTTP %s %s status=%s request=%s elapsed_ms=%d code=%s reason=%s",
                    operation.method, request.url().path(), status, request_id,
                    round((monotonic() - started) * 1000), code, reason,
                )
                logging.getLogger("xenix.telemetry").warning("desktop.http.failed", extra={
                    "xenix.request": request_trace, "code": code, "http_status": status or 0,
                    "duration_ms": round((monotonic() - started) * 1000),
                })
                failure(code)

            if not status:
                failed("offline", reply.errorString())
                return
            data = bytes(reply.readAll().data())
            if not 200 <= status < 300:
                code = error_code(status, data)
                if token and code == "session_invalid":
                    self.invalidate(token)
                failed(code, data.decode(errors="replace"))
                return
            try:
                result = operation.parse(status, data)
            except ValueError as exc:
                failed("invalid_response", response_error(exc))
                return
            success(result)

        reply.finished.connect(finished)
        return reply

    def update_profile(self, me: models.MeResponse) -> None:
        active = self.active
        if not active or active.account.id != me.id:
            return
        previous = active.account
        active.account = me
        if previous.chatModels != me.chatModels or previous.chatModelOptions != me.chatModelOptions:
            self.models_changed.emit()

    def restore(self) -> None:
        if self.credentials is None or self.restoring or self.active:
            return
        try:
            saved = self.credentials.read()
        except (ImportError, OSError):
            LOGGER.exception("Failed to read desktop credentials")
            self.notice = "credentials_unavailable"
            self.changed.emit()
            return
        if saved:
            self.verify_account(saved, remember=True, restoring=True)

    def verify_account(self, credential: Credential, *, remember: bool, restoring: bool = False) -> None:
        self._generation += 1
        self.restoring = True
        self.notice = ""
        self.changed.emit()

        def verified(account: models.MeResponse) -> None:
            if credential.account_id != account.id:
                self.clear("session_invalid")
                return
            self.restoring = False
            self.active = AccountSession(account, credential.token)
            if self.credentials and not restoring:
                try:
                    if remember:
                        self.credentials.write(credential)
                    else:
                        self.credentials.clear()
                except (ImportError, OSError):
                    LOGGER.exception("Failed to update desktop credentials")
                    self.notice = "credentials_unavailable"
            self.changed.emit()

        def failed(code: str) -> None:
            if code == "session_invalid":
                self.clear(code)
                return
            self.restoring = False
            self.notice = "restore_failed" if restoring else code
            self.changed.emit()

        self.send(api.get_me(), verified, failed, token=credential.token)

    @Slot(str)
    def invalidate(self, token: str) -> None:
        if self.active and self.active.token == token:
            self.clear("session_invalid")

    def clear(self, notice: str = "") -> None:
        self._generation += 1
        signed_in = self.active is not None
        self.active = None
        if signed_in:
            self.signed_out.emit()
        self.restoring = False
        self.checkout_keys.clear()
        self.notice = notice
        if self.credentials:
            try:
                self.credentials.clear()
            except (ImportError, OSError):
                LOGGER.exception("Failed to clear desktop credentials")
                self.notice = "credentials_clear_failed"
        self.changed.emit()

    def sign_out(self) -> None:
        active = self.active
        self.clear()
        if active is None:
            return

        def failed(code: str) -> None:
            if code != "session_invalid" and not self.notice:
                self.notice = "signout_offline"
                self.changed.emit()

        self.send(api.sign_out(), lambda _: None, failed, token=active.token)

    def shutdown(self) -> None:
        self._generation += 1
        self.active = None
        for reply in tuple(self._pending):
            reply.abort()
