from target import gateway_domain, region as reg, target
from fc_release import ALIAS
import json
import subprocess

from alibabacloud_fc20230330 import models as m
from alibabacloud_fc20230330.client import Client
from alibabacloud_tea_openapi.models import Config

account = json.loads(subprocess.check_output(["aliyun", "sts", "GetCallerIdentity"]))["AccountId"]
q = json.loads(subprocess.check_output(["aliyun", "configure", "get"]))
cfg = Config(
    access_key_id=q["access_key_id"],
    access_key_secret=q["access_key_secret"],
    security_token=q["sts_token"],
    region_id=reg,
    endpoint=account + "." + reg + ".fc.aliyuncs.com",
    connect_timeout=8000,
    read_timeout=45000,
)
c = Client(cfg)
fn = target["function"]
dom = gateway_domain
rt = m.RouteConfig(routes=[m.PathConfig(function_name=fn, methods=["GET", "POST"], path="/*", qualifier=ALIAS)])


def status():
    f = c.get_function(fn, m.GetFunctionRequest(qualifier=ALIAS)).body
    print("function", f.function_name, f.runtime, f.cpu, f.memory_size)
    d = c.get_custom_domain(dom).body
    print("domain", d.domain_name, d.protocol, [p.function_name for p in d.route_config.routes])
