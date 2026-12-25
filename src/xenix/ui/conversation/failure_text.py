"""Plain words for common model-provider failures; the raw provider text stays in the log."""

from __future__ import annotations

import logging
import re

from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication

_HTTP = re.compile(r"^llm_provider_http_(\d{3})$")
# Providers report an exhausted balance or plan as 429 or 403 with words like these.
_USAGE_WORDS = ("quota", "insufficient", "billing", "balance", "credit", "exceeded your", "usage limit")
_CONTEXT_WORDS = ("context length", "context_length", "maximum context", "too many tokens", "max_tokens")

_MESSAGES = {
    "network": QT_TRANSLATE_NOOP(
        "ProviderFailure", "Xenix could not reach the AI service. Check the network connection, then send again.",
    ),
    "key": QT_TRANSLATE_NOOP(
        "ProviderFailure", "The AI service did not accept the API key. Check the key in Settings > AI.",
    ),
    "usage": QT_TRANSLATE_NOOP(
        "ProviderFailure",
        "The AI service account has run out of usage. Top it up or raise its limit with the provider, then send again.",
    ),
    "refused": QT_TRANSLATE_NOOP(
        "ProviderFailure",
        "The AI service refused the request. The API key may have been revoked or lack access to this model. "
        "Check it in Settings > AI.",
    ),
    "busy": QT_TRANSLATE_NOOP(
        "ProviderFailure", "The AI service is busy with too many requests. Wait a minute, then send again.",
    ),
    "model": QT_TRANSLATE_NOOP(
        "ProviderFailure", "The AI service does not offer this model. Choose another model, or check Settings > AI.",
    ),
    "long": QT_TRANSLATE_NOOP(
        "ProviderFailure", "This conversation has grown too long for the model. Start a new analysis to continue.",
    ),
    "slow": QT_TRANSLATE_NOOP("ProviderFailure", "The AI service took too long to answer. Send again in a moment."),
    "down": QT_TRANSLATE_NOOP("ProviderFailure", "The AI service is having trouble right now. Send again in a moment."),
}


def failure_text(failure: object) -> str:
    """The message a person sees for a failed turn. Unknown failures keep their own message."""
    raw = str(failure)
    kind = _kind(getattr(failure, "error_code", "") or "", raw.lower())
    if kind is None:
        return raw
    logging.getLogger(__name__).info("Provider failure shown as plain text: %s", raw)
    return QCoreApplication.translate("ProviderFailure", _MESSAGES[kind])


def _kind(code: str, raw: str) -> str | None:
    if code == "llm_provider_network_error":
        return "network"
    match = _HTTP.match(code)
    if match is None:
        return None
    status = int(match.group(1))
    if status == 401:
        return "key"
    if status == 402 or (status in {403, 429} and any(word in raw for word in _USAGE_WORDS)):
        return "usage"
    if status in {403, 429, 404}:
        return {403: "refused", 429: "busy", 404: "model"}[status]
    if status == 400 and any(word in raw for word in _CONTEXT_WORDS):
        return "long"
    if status in {408, 504}:
        return "slow"
    return "down" if status >= 500 else None
