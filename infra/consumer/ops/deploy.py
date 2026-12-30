"""API release and host recovery. No FC or report schema mutations."""
import io
import tarfile

import alibabacloud_oss_v2 as oss

from host_transfer import HostDelivery
from release_journal import HostRelease
from target import api as API, render, settings
from transfer import HOST, ROOT, live_revision, local_bundle, needs_release, probe, report, require_head, run


def host_package(commit, files, operation):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))

        add("apply.sh", render(HOST / "apply-ci.sh"))
        add("operation", operation.encode())
        add("release-id", commit[:16].encode())
        if operation == "deploy":
            add("source-commit", commit.encode())
            for filename in ("monitor.py", "archive.py"):
                add(filename, (HOST / "operations" / filename).read_bytes())
            add("app/source-commit", commit.encode())
            add("app/runtime.env", "".join(k + "=" + v + "\n" for k, v in settings().items()).encode())
            for name in ("poll", "browser.mjs", "reader-policy.mjs", "xenix-jsj-viewer.service"):
                add(name, render(HOST.parent / "jinshuju" / name))
            for filename, data in files.items():
                add("app/dist/" + filename, data)
            for path in sorted((ROOT / "backend/drizzle").rglob("*")):
                if path.suffix in (".json", ".sql") and path.is_file():
                    add("app/" + str(path.relative_to(ROOT / "backend")), path.read_bytes())
            for name in ("xenix.service", "otelcol.yaml", "nginx.conf", "install.sh", "privileges.sql"):
                add(name, render(HOST / name))
    return buf.getvalue()


def verified(delivery, release):
    delivery.host(host_package(release.commit, {}, "verify"), "verify")
    probe(API, release.revision)


def restore(delivery, release):
    delivery.discard(release.prefix + "deploy.tgz")
    if release.before != release.revision:
        delivery.host(host_package(release.commit, {}, "rollback"), "rollback")
    probe(API, release.before)
    delivery.journal.finish(release.before)


def reconcile(delivery):
    pending = delivery.journal.pending(HostRelease)
    if not pending:
        return
    delivery.discard(pending.prefix + "deploy.tgz")
    try:
        verified(delivery, pending)
    except Exception:
        restore(delivery, pending)
    else:
        delivery.journal.finish(pending.revision)
        return pending.commit


def activate(delivery, release, package):
    delivery.journal.begin(release)
    try:
        try:
            delivery.host(package, "deploy")
        except (TimeoutError, oss.exceptions.OperationError):
            # Lost receipt: do not submit another migration.
            delivery.discard(release.prefix + "deploy.tgz")
            verified(delivery, release)
        else:
            probe(API, release.revision)
    except Exception:
        restore(delivery, release)
        raise
    delivery.journal.finish(release.revision)
    report("API", release.revision)


def publish(commit):
    with HostDelivery("api") as delivery:
        if reconcile(delivery) == commit:
            return
        before = live_revision(API, delivery.journal)
        if not needs_release("api", before, commit):
            print("API inputs already deployed", before)
            return
        package = host_package(commit, local_bundle("api", commit), "deploy")
        require_head(commit)
        activate(delivery, HostRelease(commit, before, delivery.prefix), package)


if __name__ == "__main__":
    run(publish)
