"""Validate externally distributed desktop endpoints before packaging."""

from collections.abc import Mapping
from ipaddress import ip_address
from urllib.parse import urlsplit


def public_url(value: str) -> str:
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment
            or url.hostname.rstrip(".").split(".")[-1] == "localhost" or any(c.isspace() for c in value)):
        raise ValueError("Desktop distribution requires a public HTTPS URL")
    try:
        address = ip_address(url.hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError("Desktop distribution requires a public HTTPS URL")
    return value.rstrip("/")


def validate_consumer_api(value: str, env: Mapping[str, str]) -> None:
    """Allow only the explicitly configured local backend during a distribution rehearsal."""
    if env.get("XENIX_LOCAL_API_PREVIEW") == "1" and value == env.get("XENIX_CONSUMER_API_URL"):
        if value == "http://127.0.0.1:8788":
            return
    public_url(value)
