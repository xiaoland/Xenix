"""Decrypt the staging migration snapshot to a new, private recovery directory."""

import argparse
import io
import os
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def unseal(archive: Path, key_file: Path, output: Path) -> None:
    key = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("Expected the operator's RSA recovery key")
    sealed = archive.read_bytes()
    offset = key.key_size // 8
    session = key.decrypt(
        sealed[:offset],
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    data = AESGCM(session).decrypt(sealed[offset : offset + 12], sealed[offset + 12 :], None)
    names = {"roles.sql", "xenix.dump"}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as bundle:
        if sorted(bundle.getnames()) != sorted(names) or not all(member.isfile() for member in bundle):
            raise ValueError("Unexpected backup contents")
        output.mkdir(mode=0o700)
        for name in sorted(names):
            source = bundle.extractfile(name)
            if source is None:
                raise ValueError("Missing backup member")
            with source, (output / name).open("xb") as dest:
                dest.write(source.read())


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("key_file", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    unseal(args.archive, args.key_file, args.output)
