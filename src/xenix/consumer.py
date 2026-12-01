"""Account session and model configuration for the consumer desktop edition."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from importlib import import_module
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from .services.ai_providers import AIProviderConfig
from .services.embedding_service import EmbeddingSettings
from .services.llm import LLMSettings


CONSUMER_API_ENV = "XENIX_CONSUMER_API_URL"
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


class ConsumerAccount(BaseModel):
    email: str
    credits: int
    subscription: str | None
    billing: bool
    billingPortal: bool
    chat: bool
    embeddingDimensions: int | None = Field(default=None, gt=0)
    embeddingProfile: str | None = None


class ConsumerToken(BaseModel):
    token: str = Field(min_length=43, max_length=43)


class ConsumerCheckout(BaseModel):
    url: str


@dataclass(frozen=True)
class AccountSession:
    account: ConsumerAccount
    token: str = field(repr=False)


class ConsumerSession:
    def __init__(self, api_url: str) -> None:
        self.api_url = api_url
        self.active: AccountSession | None = None


class ConsumerConversationSettings:
    def __init__(self, session: ConsumerSession) -> None:
        self.session = session

    def load(self) -> LLMSettings:
        active = self.session.active
        return LLMSettings(
            providers=[AIProviderConfig(
                key="xenix-cloud", display_name="Xenix", base_url=self.session.api_url, models=["chat"],
                api_key=active.token if active else "",
            )],
            default_fq_model_key="xenix-cloud/chat",
            retry_attempts=1,
        )


class ConsumerEmbeddingSettings:
    def __init__(self, session: ConsumerSession) -> None:
        self.session = session

    def load(self) -> EmbeddingSettings:
        active = self.session.active
        if active is None or active.account.embeddingDimensions is None:
            return EmbeddingSettings()
        return EmbeddingSettings(
            enabled=True, provider_key=f"xenix-cloud-{active.account.embeddingProfile}",
            base_url=self.session.api_url, api_key=active.token, model="embedding",
            dimensions=active.account.embeddingDimensions,
        )
