"""Select all consumer desktop links together from a single deployment inventory."""
import hashlib
import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/consumer/ops"))
from target import api, gateway, target


host = target["website"]["host"]
if not re.fullmatch(r"[a-zA-Z0-9.-]+", host):
    raise ValueError("Invalid desktop website host")

if "--release" in sys.argv and target["rehearsal"]:
    raise ValueError("A release requires a public deployment target")
template = (ROOT / "website/legal/consumer.html").read_text(encoding="utf-8")
scope = target["purchaseScope"]
prices = ",".join(map(str, target["pricesFen"]))
revision = hashlib.sha256(f"{template}\n{prices}\n{scope}".encode()).hexdigest()[:32]

with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
    if sys.platform == "win32" and "previewDownloads" in target and "--release" not in sys.argv:
        cfg = target["previewDownloads"]
        origin = f"https://{cfg['bucket']}.oss-{cfg['region']}.aliyuncs.com/published/{cfg['prefix']}"
        print(f"XENIX_COMPONENT_BASE_URL={origin}", file=output)
    print(f"XENIX_CONSUMER_NOTICE={revision}", file=output)
    print(f"XENIX_CONSUMER_PURCHASE_SCOPE={scope}", file=output)
    print(f"XENIX_CONSUMER_API_URL={api}", file=output)
    print(f"XENIX_CONSUMER_GATEWAY_URL={gateway}", file=output)
    print(f"XENIX_CONSUMER_WEBSITE_URL=https://{host}", file=output)
