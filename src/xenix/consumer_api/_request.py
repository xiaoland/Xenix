"""Keep generated HTTP operations independent of Qt and the model transport."""

import json
from dataclasses import dataclass, field
from functools import cache
from typing import cast
from urllib.parse import quote, urlencode

from pydantic import TypeAdapter


@cache
def _adapter(schema: object) -> TypeAdapter[object]:
    return TypeAdapter(schema)


def segment(value: str) -> str:
    if value in ("", ".", ".."):
        raise ValueError("Invalid path segment")
    return quote(value, safe="")


@dataclass(frozen=True, slots=True)
class Request[T]:
    method: str
    path: str
    _responses: dict[int, object] = field(repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    body: bytes | None = field(default=None, repr=False)

    def parse(self, status: int, data: bytes) -> T:
        if status not in self._responses:
            raise ValueError(f"Unexpected HTTP status {status}")
        schema = self._responses[status]
        if schema is None and data:
            raise ValueError("Expected an empty response")
        return cast(T, _adapter(schema).validate_json(data if schema is not None else b"null", strict=True))


def request[T](
    method: str,
    path: str,
    responses: dict[int, object],
    *,
    headers: dict[str, str | None] | None = None,
    query: dict[str, str | None] | None = None,
    body: object = None,
) -> Request[T]:
    params = urlencode({k: v for k, v in (query or {}).items() if v is not None})
    return Request(
        method,
        f"{path}?{params}" if params else path,
        responses,
        {k: v for k, v in (headers or {}).items() if v is not None},
        json.dumps(body, allow_nan=False, ensure_ascii=False).encode() if body is not None else None,
    )
