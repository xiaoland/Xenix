from __future__ import annotations

import pytest

from xenix.exceptions import ValidationError
from xenix.ui.conversation.failure_text import failure_text


def _failure(code: str, message: str = "LLM provider request failed with HTTP 400 at https://x/v1.") -> ValidationError:
    return ValidationError(message, error_code=code)


@pytest.mark.parametrize(("code", "message", "expected"), [
    ("llm_provider_http_429", "You exceeded your current quota (insufficient_quota)", "run out of usage"),
    ("llm_provider_http_429", "Rate limit reached for requests", "too many requests"),
    ("llm_provider_http_403", "Key has been revoked", "may have been revoked"),
    ("llm_provider_http_403", "Insufficient balance", "run out of usage"),
    ("llm_provider_http_401", "Incorrect API key provided", "API key"),
    ("llm_provider_http_404", "model not found", "does not offer this model"),
    ("llm_provider_http_400", "This model's maximum context length is 128000 tokens", "too long"),
    ("llm_provider_http_503", "upstream unavailable", "having trouble"),
    ("llm_provider_network_error", "LLM provider stream failed: timed out", "could not reach"),
])
def test_common_provider_failures_read_as_plain_words(qapp, code, message, expected) -> None:
    text = failure_text(_failure(code, message))
    assert expected in text
    assert "HTTP" not in text and message not in text


def test_unknown_failures_keep_their_message(qapp) -> None:
    assert failure_text(_failure("llm_provider_http_400", "Bad tool schema")) == "Bad tool schema"
    assert failure_text(RuntimeError("boom")) == "boom"
