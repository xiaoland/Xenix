"""Publish a consumer preview without changing the stable installer or update feed."""
import hashlib
import json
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


def publish_components(store, prefix):
    for catalog in (
        ROOT / "dist/candidate/knowledge-vector/vector_catalog.json",
        ROOT / "dist/knowledge-ocr/runtime_catalog.json",
    ):
        item = json.loads(catalog.read_text(encoding="utf-8"))
        archive = catalog.parent / item["artifact_name"]
        if archive.parent != catalog.parent or not archive.name.endswith(f"-{item['artifact_sha256']}.zip"):
            raise ValueError("Invalid runtime catalog")
        key = f"{prefix}/{archive.name}"
        # The same content-addressed component can be used by older installations.
        store.upload_file(key, archive, immutable=True, cache_control="public,max-age=31536000,immutable")
        store.verify_public(key, item["artifact_sha256"])
        print(f"Verified {key} sha256={item['artifact_sha256']}")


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
        if variant == "windows":
            publish_components(store, key.rsplit("/", 1)[0])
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
