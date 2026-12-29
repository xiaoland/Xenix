"""Publish a consumer preview without changing the stable installer or update feed."""
import hashlib
import os
from pathlib import Path
import platform
import sys
import tempfile

import oss2

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "infra/consumer/ops"), str(ROOT / "scripts")]
from oss_release_store import OssReleaseStore
from target import target


def publish():
    cfg = target["previewDownloads"]
    if sys.platform == "win32":
        variant, pattern = "windows", "candidate/*-Setup.exe"
    else:
        arch = platform.machine()
        variant, pattern = f"macos-{arch}", f"macos-{arch}/*.dmg"
    installer, = (ROOT / "dist").glob(pattern)
    key = f"published/{cfg['prefix']}/{cfg['files'][variant]}"
    endpoint = f"oss-{cfg['region']}.aliyuncs.com"
    auth = oss2.StsAuth(os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"],
                        os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"],
                        os.environ["ALIBABA_CLOUD_SECURITY_TOKEN"])
    with tempfile.TemporaryDirectory() as tmp:
        store = OssReleaseStore(
            oss2.Bucket(auth, f"https://{endpoint}", cfg["bucket"]),
            public_origin=f"https://{cfg['bucket']}.{endpoint}/published",
            checkpoint_root=Path(tmp),
        )
        with installer.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        store.upload_file(key, installer, immutable=False, cache_control="no-cache")
        store.verify_public(key, digest)
        store.require_no_cache(key)
        print(f"Verified {key} sha256={digest}")


if __name__ == "__main__":
    try:
        publish()
    except oss2.exceptions.OssError as error:
        raise SystemExit(f"OSS {error.status} {error.code} ({error.request_id})") from None
