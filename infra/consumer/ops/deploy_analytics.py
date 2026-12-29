"""Publish the BI schema independently of the HTTP process and model gateway."""
import hashlib
import os

from host_transfer import HostDelivery
from transfer import ROOT, report, require_head, run


def publish(commit):
    sql = (ROOT / "analytics/consumer.sql").read_bytes()
    digest = hashlib.sha256(sql).hexdigest()
    with HostDelivery("analytics") as delivery:
        if delivery.journal.confirmed() == digest and os.environ["GITHUB_EVENT_NAME"] != "workflow_dispatch":
            print("Views already applied")
            return
        require_head(commit)
        delivery.host(sql, "views")
        delivery.journal.finish(digest)
        report("PostgreSQL BI", commit[:16])


if __name__ == "__main__":
    run(publish)
