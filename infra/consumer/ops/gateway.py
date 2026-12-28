from target import api_domain, region, name
import base64
import hashlib
import json
import logging
from pathlib import Path
import secrets
import subprocess
import sys

import alibabacloud_oss_v2 as oss

from delivery import outputs, priv
from fc import account, c, fn, m, status
from fc_release import active_version, gateway_input, publish_version, require_route, runtime_layers, settings_input, switch
from host import shared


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
    require_route(c)
    previous = active_version(c)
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
    uploads = []

    def stage(_name, payload):
        client, bucket, key = upload(payload)
        uploads.append((client, bucket, key))
        return m.InputCodeLocation(oss_bucket_name=bucket, oss_object_name=key)

    try:
        if "--settings-only" in sys.argv:
            live = c.get_function(fn, m.GetFunctionRequest(qualifier=previous)).body
            latest = c.get_function(fn, m.GetFunctionRequest()).body
            args = settings_input(live, latest, conf)
        else:
            code = edge.read_bytes()
            args = gateway_input(code, runtime_layers(c, account, stage), stage, account)
            args.description = f"Xenix {name} | Agentgateway + voice + wallet adapter"
            conf["XENIX_REVISION"] = hashlib.sha256(code).hexdigest()[:16]
            args.environment_variables = conf
            args.internet_access = True
            cfg = outputs["gateway_vpc"]["value"]
            args.vpc_config = m.VPCConfig(vpc_id=cfg["vpcId"], v_switch_ids=cfg["vSwitchIds"], security_group_id=cfg["securityGroupId"])
        c.update_function(fn, m.UpdateFunctionRequest(body=args))
        version = publish_version(c, "Update gateway settings" if "--settings-only" in sys.argv else "Recovered gateway " + conf["XENIX_REVISION"])
        if active_version(c) != previous:
            raise RuntimeError("FC alias changed during recovery")
        switch(c, version)
    finally:
        for client, bucket, key in uploads:
            client.delete_object(oss.DeleteObjectRequest(bucket=bucket, key=key))
    status()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        deploy()
    except Exception as exc:
        print("Gateway recovery failed", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
