"""Validate externally distributed desktop endpoints before packaging."""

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
