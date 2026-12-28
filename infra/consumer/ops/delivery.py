from target import region
import base64
import datetime
import hashlib
import json
import secrets
import subprocess

import alibabacloud_oss_v2 as oss
import remote
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

R = remote.keys
priv = R / "private"
outputs = json.loads((R / "cloud/outputs.json").read_text())


def command(script):
    out, rc = remote.read(remote.run(script, 230), 245)
    if rc:
        raise RuntimeError("ECS execution failed. Check the unit and migration status.")
    return out


def deliver(content):
    target = "/root/xenix/deploy.tar.gz"
    mode = "600"
    cert = serialization.load_pem_public_key(command("cat /root/xenix/wrap.pub").encode())
    session = AESGCM.generate_key(256)
    envelope = cert.encrypt(
        session, padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    )
    nonce = secrets.token_bytes(12)
    data = nonce + AESGCM(session).encrypt(nonce, content, None)
    key = "sealed/" + secrets.token_hex(20)
    bucket = outputs["delivery"]["value"]
    q = json.loads(subprocess.check_output(["aliyun", "configure", "get"]))
    config = oss.config.load_default()
    config.credentials_provider = oss.credentials.StaticCredentialsProvider(
        q["access_key_id"], q["access_key_secret"], q["sts_token"]
    )
    config.region = region
    client = oss.Client(config)
    client.put_object(oss.PutObjectRequest(bucket=bucket, key=key, body=data))
    try:
        config2 = oss.config.load_default()
        config2.credentials_provider = config.credentials_provider
        config2.region = config.region
        config2.use_internal_endpoint = True
        local = oss.Client(config2)
        uri = local.presign(oss.GetObjectRequest(bucket=bucket, key=key), expires=datetime.timedelta(minutes=5)).url
        if not uri.startswith("https://" + bucket + f".oss-{region}-internal.aliyuncs.com/"):
            raise ValueError("Invalid OSS endpoint")
        output = command(f"""d=$(mktemp -d)
trap 'rm -f "$d/a" "$d/key";rmdir "$d"' EXIT
curl --max-time 75 --retry 1 -fsS '{uri}' -o "$d/a"
echo '{base64.b64encode(envelope).decode()}' |base64 -d |openssl pkeyutl -decrypt -inkey /root/xenix/wrap.pem -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -out "$d/key"
python3 - "$d" <<'ENDPY'
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pathlib import Path
import sys,os
p=Path(sys.argv[1])
b=(p/'a').read_bytes()
t=Path('{target}')
v=AESGCM((p/'key').read_bytes()).decrypt(b[:12],b[12:],None)
t.with_suffix('.upload').write_bytes(v)
t.with_suffix('.upload').chmod(0o{mode})
os.replace(t.with_suffix('.upload'),t)
ENDPY
echo '{hashlib.sha256(content).hexdigest()}  {target}'|sha256sum -c -""")
        print(output.strip())
    finally:
        client.delete_object(oss.DeleteObjectRequest(bucket=bucket, key=key))
