from target import api_domain, region, name
import base64
import hashlib
import io
import sys
import json
import subprocess
import secrets
import urllib.request
import alibabacloud_oss_v2 as oss
import zipfile
from pathlib import Path

from delivery import outputs, priv
from fc import c, fn, m, status
from host import shared
from locations import tools_dir


AGENT_DIGEST = "69ed119d794b772eaeab84e7384043a8557c3b336c7a1988284ad682549bb191"


def agent_runtime():
    binary = tools_dir() / "runtime" / "agentgateway-1.8.1"
    if not binary.is_file():
        url = "https://github.com/agentgateway/agentgateway/releases/download/v1.8.1/agentgateway-linux-amd64"
        with urllib.request.urlopen(url, timeout=90) as response:
            data = response.read(110_000_000)
        if hashlib.sha256(data).hexdigest() != AGENT_DIGEST:
            raise ValueError("Unexpected Agentgateway download")
        binary.write_bytes(data)
        binary.chmod(0o700)
    if hashlib.sha256(binary.read_bytes()).hexdigest() != AGENT_DIGEST:
        raise ValueError("Unexpected Agentgateway binary")
    return binary


def upload(payload):
    q = json.loads(subprocess.check_output(["aliyun", "configure", "get"]))
    cfg = oss.config.load_default()
    cfg.credentials_provider = oss.credentials.StaticCredentialsProvider(
        q["access_key_id"], q["access_key_secret"], q["sts_token"]
    )
    cfg.region = region
    client = oss.Client(cfg)
    bucket = outputs["delivery"]["value"]
    key = "gateway/" + secrets.token_hex(16) + ".zip"
    client.put_object(oss.PutObjectRequest(bucket=bucket, key=key, body=payload))
    return client, bucket, key


def deploy():
    conf = shared()
    conf.update(
        {
            "NODE_ENV": "production",
            "GATEWAY_VERIFY_KEY": base64.b64encode((priv / "jwt-public.pem").read_bytes()).decode(),
            "GATEWAY_CONFIG_KEY": base64.b64encode((priv / "config-key").read_bytes()).decode(),
            "LEDGER_HOST": outputs["private_ip"]["value"],
            "LEDGER_TLS_NAME": api_domain,
        }
    )
    edge = Path(__file__).resolve().parents[3] / "backend/dist/services/edge.mjs"
    conf["XENIX_REVISION"] = hashlib.sha256(edge.read_bytes()).hexdigest()[:16]
    cfg = outputs["gateway_vpc"]["value"]
    vpc = m.VPCConfig(vpc_id=cfg["vpcId"], v_switch_ids=cfg["vSwitchIds"], security_group_id=cfg["securityGroupId"])
    args = m.UpdateFunctionInput(
        description=f"Xenix {name} | Agentgateway 1.8.1 + voice + wallet adapter",
        environment_variables=conf,
        internet_access=True,
        cpu=0.5,
        memory_size=512,
        instance_concurrency=5,
        timeout=620,
        vpc_config=vpc,
        custom_runtime_config=m.CustomRuntimeConfig(command=["/code/node"], args=["/code/edge.mjs"], port=9000),
    )
    uploaded = None
    if "--settings-only" not in sys.argv:
        # The Node binary is pinned locally and included in the FC package, with no database credentials.
        node = tools_dir() / "runtime/node"
        if (
            hashlib.sha256(node.read_bytes()).hexdigest()
            != "e6ec2c188d83d813f81f2de8aea084d74dce603ac1abedd0a30ad941b10087b2"
        ):
            raise ValueError("Unexpected Node runtime digest")
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as z:
            z.write(node, "node")
            z.write(edge, "edge.mjs")
            z.write(agent_runtime(), "agentgateway")
        uploaded = upload(stream.getvalue())
        args.code = m.InputCodeLocation(oss_bucket_name=uploaded[1], oss_object_name=uploaded[2])
    try:
        result = c.update_function(fn, m.UpdateFunctionRequest(body=args))
    finally:
        if uploaded:
            client, bucket, key = uploaded
            client.delete_object(oss.DeleteObjectRequest(bucket=bucket, key=key))
    print("update", result.status_code, result.body.state, result.body.last_update_status)
    status()
    c.put_concurrency_config(fn, m.PutConcurrencyConfigRequest(body=m.PutConcurrencyInput(reserved_concurrency=10)))


if __name__ == "__main__":
    try:
        deploy()
    except Exception as exc:
        print(type(exc).__name__, getattr(exc, "code", "unknown"), file=sys.stderr)
        raise SystemExit(1) from None
