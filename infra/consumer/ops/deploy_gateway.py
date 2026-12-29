"""Publish only the gateway. The ECS is never contacted by this workflow."""
from alibabacloud_fc20230330 import models as fc
from alibabacloud_fc20230330.client import Client as FC
from alibabacloud_tea_openapi.models import Config

from fc_release import FUNCTION, active_version, gateway_input, publish_version, require_route, runtime_layers, switch
from release_journal import GatewayRelease
from target import gateway as AI, region as REGION
from transfer import Transfer, live_revision, local_bundle, needs_release, probe, report, require, require_head, run


class GatewayDelivery(Transfer):
    def __init__(self):
        super().__init__("gateway")
        self.fc = FC(Config(**self.auth, region_id=REGION, endpoint=f"{self.account}.{REGION}.fc.aliyuncs.com", read_timeout=60000))

    def fc_source(self, name, package):
        key = self.upload(name + ".zip", package)
        return fc.InputCodeLocation(oss_bucket_name=self.bucket, oss_object_name=key)

    def stage_gateway(self, commit, code):
        layers = runtime_layers(self.fc, self.account, self.fc_source)
        body = gateway_input(code, layers, self.fc_source, self.account)
        self.fc.update_function(FUNCTION, fc.UpdateFunctionRequest(body=body))
        version = publish_version(self.fc, "Xenix " + commit)
        print("FC published version", version, flush=True)
        return version

def verify(client, version, expected):
    require_route(client)
    require(active_version(client) == version, "Gateway alias changed")
    probe(AI, expected)


def restore(delivery, release):
    require_route(delivery.fc)
    serving = active_version(delivery.fc)
    if serving == release.candidate:
        switch(delivery.fc, release.previous)
    else:
        require(serving == release.previous, "Unrelated alias change, recovery still pending")
    verify(delivery.fc, release.previous, release.before)
    delivery.journal.finish(release.before)


def reconcile(delivery):
    release = delivery.journal.pending(GatewayRelease)
    if not release:
        return
    try:
        verify(delivery.fc, release.candidate, release.revision)
    except Exception:
        restore(delivery, release)
    else:
        delivery.journal.finish(release.revision)
        return release.commit


def activate(delivery, release):
    delivery.journal.begin(release)
    try:
        require_head(release.commit)
        require_route(delivery.fc)
        require(active_version(delivery.fc) == release.previous, "Gateway alias changed before switch")
        switch(delivery.fc, release.candidate)
        verify(delivery.fc, release.candidate, release.revision)
    except Exception:
        restore(delivery, release)
        raise
    delivery.journal.finish(release.revision)
    report(f"FC {release.previous} → {release.candidate}", release.revision)


def publish(commit):
    with GatewayDelivery() as delivery:
        require_route(delivery.fc)
        if reconcile(delivery) == commit:
            return
        previous = active_version(delivery.fc)
        before = live_revision(AI, delivery.journal)
        if not needs_release("gateway", before, commit):
            print("Gateway inputs already deployed", before)
            return
        code = local_bundle("gateway", commit)["edge.mjs"]
        require_head(commit)
        candidate = delivery.stage_gateway(commit, code)
        activate(delivery, GatewayRelease(commit, before, previous, candidate))


if __name__ == "__main__":
    run(publish)
