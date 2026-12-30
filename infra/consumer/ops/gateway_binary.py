"""Read and verify a pinned executable before either packaging it or running it locally."""
import hashlib
import io
import tarfile
from urllib.request import urlopen


def verified_binary(name, spec):
    with urlopen(spec["url"], timeout=120) as response:
        data = response.read(160 * 1024 * 1024)
    if "member" in spec:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as source:
            data = source.extractfile(spec["member"]).read()
    if hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError(f"Unexpected {name} binary")
    return data
