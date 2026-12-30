"""OSS transport and public URL verification for release publication."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import time
from urllib.parse import quote

import oss2
import requests


_UPLOAD_THRESHOLD = 64 * 1024 * 1024
_UPLOAD_PART_SIZE = 16 * 1024 * 1024


class _ProgressHeartbeat:
    def __init__(self, *, operation: str, interval_seconds: int = 60) -> None:
        self._operation = operation
        self._interval_seconds = interval_seconds
        self._last = 0.0
        self._started = time.monotonic()

    def __call__(self, consumed: int, total: int) -> None:
        now = time.monotonic()
        if consumed == total or now - self._last >= self._interval_seconds:
            percent = 100.0 if not total else consumed * 100.0 / total
            elapsed = max(now - self._started, 0.001)
            rate_mib_s = consumed / elapsed / (1024 * 1024)
            print(
                f"progress operation={self._operation} "
                f"bytes={consumed}/{total} percent={percent:.1f} "
                f"rate_mib_s={rate_mib_s:.2f}",
                flush=True,
            )
            self._last = now


class OssReleaseStore:
    def __init__(
        self,
        bucket,
        *,
        public_origin: str,
        checkpoint_root: Path,
    ) -> None:
        self.bucket = bucket
        self.public_origin = public_origin.rstrip("/")
        self.checkpoint_store = oss2.ResumableStore(root=str(checkpoint_root))

    @classmethod
    def from_environment(cls, *, checkpoint_root: Path) -> OssReleaseStore:
        auth = oss2.Auth(
            os.environ["ALIYUN_ACCESS_KEY_ID"],
            os.environ["ALIYUN_ACCESS_KEY_SECRET"],
        )
        bucket = oss2.Bucket(
            auth,
            os.environ["OSS_ENDPOINT"],
            os.environ["OSS_BUCKET"],
        )
        return cls(
            bucket,
            public_origin=os.environ["RELEASES_OSS_PUBLIC_URL"],
            checkpoint_root=checkpoint_root,
        )

    def exists(self, key: str) -> bool:
        return bool(self.bucket.object_exists(key))

    def read(self, key: str) -> bytes:
        return self.bucket.get_object(key).read()

    def size(self, key: str) -> int:
        return int(self.bucket.get_object_meta(key).content_length)

    def put_bytes_immutable(self, key: str, data: bytes) -> None:
        if self.exists(key):
            if self.read(key) != data:
                raise RuntimeError(f"Conflicting immutable release object: {key}")
            return
        self.bucket.put_object(
            key,
            data,
            headers={"x-oss-forbid-overwrite": "true"},
        )

    def upload_file(
        self,
        key: str,
        path: Path,
        *,
        immutable: bool,
        cache_control: str | None = None,
    ) -> None:
        if immutable and self.exists(key):
            if self.size(key) != path.stat().st_size:
                raise RuntimeError(f"Conflicting immutable release object: {key}")
            return
        headers: dict[str, str] = {}
        if immutable:
            headers["x-oss-forbid-overwrite"] = "true"
        if cache_control:
            headers["Cache-Control"] = cache_control
        print(
            f"upload_start key={key} bytes={path.stat().st_size} "
            f"multipart_threshold={_UPLOAD_THRESHOLD} "
            f"part_size={_UPLOAD_PART_SIZE} threads=4 resumable=true",
            flush=True,
        )
        # Keep the same checkpoint store across transient network disconnects.
        for attempt in range(4):
            try:
                oss2.resumable_upload(
                    self.bucket,
                    key,
                    str(path),
                    store=self.checkpoint_store,
                    headers=headers,
                    multipart_threshold=_UPLOAD_THRESHOLD,
                    part_size=_UPLOAD_PART_SIZE,
                    progress_callback=_ProgressHeartbeat(operation=f"upload:{key}"),
                    num_threads=4,
                )
                break
            except oss2.exceptions.RequestError:
                if attempt == 3:
                    raise
                delay = 2 ** attempt
                print(f"upload_interrupted key={key} retry_in={delay}s", flush=True)
                time.sleep(delay)
        print(f"upload_complete key={key}", flush=True)

    def put_bytes_mutable(self, key: str, data: bytes) -> None:
        self.bucket.put_object(key, data, headers={"Cache-Control": "no-cache"})

    def delete(self, key: str) -> None:
        self.bucket.delete_object(key)

    def copy(
        self,
        source: str,
        destination: str,
        *,
        immutable: bool,
        cache_control: str | None = None,
    ) -> None:
        headers: dict[str, str] = {}
        if immutable:
            headers["x-oss-forbid-overwrite"] = "true"
        if cache_control:
            headers.update(
                {
                    "x-oss-metadata-directive": "REPLACE",
                    "Cache-Control": cache_control,
                    "Content-Type": "application/octet-stream",
                }
            )
        self.bucket.copy_object(
            self.bucket.bucket_name,
            source,
            destination,
            headers=headers,
        )

    def _public_url(self, key: str) -> str:
        prefix = "published/"
        if not key.startswith(prefix):
            raise RuntimeError(f"Object is outside the published prefix: {key}")
        relative = key.removeprefix(prefix)
        encoded = "/".join(quote(part, safe="") for part in relative.split("/"))
        return f"{self.public_origin}/{encoded}"

    def public_digest(self, key: str) -> str:
        with requests.get(self._public_url(key), stream=True, timeout=120) as response:
            response.raise_for_status()
            expected = int(response.headers.get("Content-Length") or 0)
            consumed = 0
            value = hashlib.sha256()
            heartbeat = _ProgressHeartbeat(operation=f"verify:{key}")
            for chunk in response.iter_content(1024 * 1024):
                if not chunk:
                    continue
                value.update(chunk)
                consumed += len(chunk)
                heartbeat(consumed, expected)
            if not expected:
                heartbeat(consumed, consumed)
            return value.hexdigest()

    def verify_public(self, key: str, expected_sha256: str) -> None:
        # Adapter retries stop at the response headers. A stalled body must
        # restart with a fresh hash, including for mutable installer aliases.
        for attempt in range(3):
            try:
                self._verify_download(key, expected_sha256)
                return
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
                if attempt == 2:
                    raise
                delay = 2 ** attempt
                print(f"verification_interrupted key={key} retry_in={delay}s", flush=True)
                time.sleep(delay)

    def _verify_download(self, key: str, expected_sha256: str) -> None:
        if self.public_digest(key) != expected_sha256:
            raise RuntimeError(f"Public release URL hash mismatch: {key}")
        ranged = requests.get(
            self._public_url(key),
            headers={"Range": "bytes=0-0"},
            timeout=30,
        )
        if ranged.status_code != 206:
            raise RuntimeError(f"Public release URL Range request failed: {key}")

    def require_no_cache(self, key: str) -> None:
        response = requests.head(self._public_url(key), timeout=30)
        response.raise_for_status()
        if "no-cache" not in response.headers.get("Cache-Control", "").lower():
            raise RuntimeError(f"Public release cache metadata is invalid: {key}")
