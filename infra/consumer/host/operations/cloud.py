"""Short-lived ECS role credentials. No keys on disk or in cloud-assistant commands."""
import json
from pathlib import Path
import sys
from urllib.request import Request, build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'lib'))
cfg = json.loads((ROOT / 'config.json').read_text())


def credentials():
    origin = "http://100.100.100.200/latest/"
    opener = build_opener(ProxyHandler({}))
    with opener.open(Request(origin + "api/token", method="PUT",
                             headers={"X-aliyun-ecs-metadata-token-ttl-seconds": "60"}), timeout=3) as r:
        token = r.read().decode()
    with opener.open(Request(origin + "meta-data/ram/security-credentials/" + cfg['role'],
                             headers={"X-aliyun-ecs-metadata-token": token}), timeout=3) as r:
        data = json.load(r)
    return data['AccessKeyId'], data['AccessKeySecret'], data['SecurityToken']
