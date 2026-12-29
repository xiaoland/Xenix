import base64
import hashlib
import os
import secrets
import sys
import time
from datetime import timedelta

import alibabacloud_oss_v2 as oss
from alibabacloud_ecs20140526 import models as ecs
from alibabacloud_ecs20140526.client import Client as ECS
from alibabacloud_tea_openapi.models import Config

from transfer import Transfer, require
from target import region as REGION
from release_journal import read_object


class HostDelivery(Transfer):
    def __init__(self, component):
        super().__init__(component)
        self.ecs = ECS(Config(**self.auth, region_id=REGION, endpoint=f"ecs.{REGION}.aliyuncs.com"))

    def host(self, data, operation):
        key = self.upload(operation + ".tgz", data)
        ack = self.prefix + operation + "-" + secrets.token_hex(8) + ".result"
        self.keys.add(ack)
        source = self.vpc.presign(oss.GetObjectRequest(bucket=self.bucket, key=key), expires=timedelta(minutes=8)).url
        result = self.vpc.presign(oss.PutObjectRequest(bucket=self.bucket, key=ack), expires=timedelta(minutes=8)).url
        digest = hashlib.sha256(data).hexdigest()
        ticket = base64.b64encode(f"{source}\n{digest}\n{result}\n".encode()).decode()
        submission = self.ecs.invoke_command(ecs.InvokeCommandRequest(
            region_id=REGION, command_id=os.environ["DEPLOY_COMMAND"], instance_id=[os.environ["DEPLOY_INSTANCE"]],
            client_token=secrets.token_hex(16), parameters={"ticket": ticket},
        ))
        print("Deployment host command submitted", operation, submission.body.invoke_id, flush=True, file=sys.stderr)
        until = time.monotonic() + 330
        while time.monotonic() < until:
            receipt = read_object(self.store, self.bucket, ack)
            if receipt is None:
                time.sleep(4)
                continue
            if receipt in (b"failed-install", b"failed-download"):
                raise RuntimeError("Host " + receipt.decode())
            require(receipt == ("ok-" + digest).encode(), "Host receipt mismatch")
            return
        raise TimeoutError("Host did not confirm delivery")
