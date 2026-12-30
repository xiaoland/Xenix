"""One pending operation per component. No signed URLs, provider responses or credentials."""
from dataclasses import asdict, dataclass
import json
import re

import alibabacloud_oss_v2 as oss


def read_object(store, bucket, key):
    try:
        return store.get_object(oss.GetObjectRequest(bucket=bucket, key=key)).body.read()
    except oss.exceptions.OperationError as exc:
        error = exc.unwrap()
        if isinstance(error, oss.exceptions.ServiceError) and error.code == "NoSuchKey":
            return None
        raise


@dataclass(frozen=True)
class Release:
    commit: str
    before: str

    def __post_init__(self):
        if not re.fullmatch("[a-f0-9]{40}", self.commit) or not re.fullmatch("[a-f0-9]{16}", self.before):
            raise ValueError("Invalid release coordinates")

    @property
    def revision(self):
        return self.commit[:16]


@dataclass(frozen=True)
class HostRelease(Release):
    prefix: str

    def __post_init__(self):
        super().__post_init__()
        if not re.fullmatch(r"actions/api/[a-f0-9]{32}/", self.prefix):
            raise ValueError("Invalid delivery path")


@dataclass(frozen=True)
class GatewayRelease(Release):
    previous: str
    candidate: str

    def __post_init__(self):
        super().__post_init__()
        if not self.previous.isdigit() or not self.candidate.isdigit():
            raise ValueError("Expected numeric versions")


class Journal:
    def __init__(self, store, bucket, component):
        self.store, self.bucket = store, bucket
        self.key = f"actions/{component}/pending.json"
        self.last = f"actions/{component}/confirmed"

    def pending(self, record):
        raw = read_object(self.store, self.bucket, self.key)
        return record(**json.loads(raw)) if raw is not None else None

    def begin(self, release):
        self.store.put_object(oss.PutObjectRequest(
            bucket=self.bucket, key=self.key, body=json.dumps(asdict(release)).encode(), forbid_overwrite=True,
        ))

    def confirmed(self):
        raw = read_object(self.store, self.bucket, self.last)
        return raw.decode() if raw else None

    def finish(self, revision):
        self.store.put_object(oss.PutObjectRequest(bucket=self.bucket, key=self.last, body=revision.encode()))
        self.store.delete_object(oss.DeleteObjectRequest(bucket=self.bucket, key=self.key))
