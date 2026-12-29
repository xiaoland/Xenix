"""Select all consumer desktop links together for a rehearsal build."""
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

with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
    print(f"XENIX_CONSUMER_API_URL={api}", file=output)
    print(f"XENIX_CONSUMER_GATEWAY_URL={gateway}", file=output)
    print(f"XENIX_CONSUMER_WEBSITE_URL=https://{host}", file=output)
