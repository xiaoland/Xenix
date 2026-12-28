"""Recover across runner cancellation using the existing private delivery bucket."""
from dataclasses import asdict, dataclass
import json
import re

import alibabacloud_oss_v2 as oss


@dataclass(frozen=True)
class Release:
    commit: str
    before: str
    previous: str
    candidate: str
    prefix: str

    @property
    def revision(self):
        return self.commit[:16]

    def __post_init__(self):
        for value, pattern in ((self.commit, r"[a-f0-9]{40}"), (self.before, r"[a-f0-9]{16}"),
                               (self.previous, r"[0-9]+"), (self.candidate, r"[0-9]+"),
                               (self.prefix, r"actions/[a-f0-9]{32}/")):
            if not re.fullmatch(pattern, value):
                raise ValueError("Invalid release coordinates")


def read_object(store, bucket, key):
    try:
        return store.get_object(oss.GetObjectRequest(bucket=bucket, key=key)).body.read()
    except oss.exceptions.OperationError as exc:
        error = exc.unwrap()
        if isinstance(error, oss.exceptions.ServiceError) and error.code == "NoSuchKey":
            return None
        raise


class Journal:
    """One record per target, shared by serialized CD runs. Never write credentials or URLs."""
    def __init__(self, store, bucket, function):
        self.store, self.bucket = store, bucket
        self.key = f"actions/{function}/pending.json"

    def pending(self):
        raw = read_object(self.store, self.bucket, self.key)
        return Release(**json.loads(raw)) if raw is not None else None

    def begin(self, release):
        self.store.put_object(oss.PutObjectRequest(
            bucket=self.bucket, key=self.key, body=json.dumps(asdict(release)).encode(), forbid_overwrite=True,
        ))

    def finish(self):
        self.store.delete_object(oss.DeleteObjectRequest(bucket=self.bucket, key=self.key))
