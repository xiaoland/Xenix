"""Publish selected screenshots from CI without checking out the pull request."""

import io
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

from ui_screenshots import PAGE, comment, comparisons, gallery, visible_change

REPO = os.environ["GITHUB_REPOSITORY"]
ROOT = f"repos/{REPO}"
BRANCH = "refs/heads/ui-previews"
MARKER = "<!-- xenix-ui-review -->"
DESKTOP = ("src/xenix/ui/", "src/xenix/resources/", "src/xenix/translations/", "scripts/ui_lab/", "tests/ui/")
SITE = (
    "website/index.html",
    "website/gallery/",
    "website/enterprise/",
    "website/public/",
    "website/src/",
    "website/scripts/",
    "website/legal/",
    "website/vite.config.ts",
)
PATTERNS = {
    "website": PAGE.pattern,
    "gallery": r"[a-z0-9-]+\.png",
    "ui-artifacts": r"(?:scenarios/[^/]+/([\w.-]+)/actual|consumer/([\w.-]+))\.png",
}


def api(path, method="GET", **payload):
    args = ["gh", "api", "--method", method, f"{ROOT}/{path}"]
    if payload:
        args.extend(["--input", "-"])
    return json.loads(subprocess.check_output(args, input=json.dumps(payload).encode() if payload else None))


def screenshots(artifact, kind):
    archive = subprocess.check_output(["gh", "api", f"{ROOT}/actions/artifacts/{artifact['id']}/zip"])
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for entry in bundle.infolist():
            match = re.fullmatch(PATTERNS[kind], entry.filename, re.ASCII)
            if not match or entry.file_size > 10 * 1024 * 1024:
                continue
            data = bundle.read(entry)
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                name = match[match.lastindex] + ".png" if kind == "ui-artifacts" else entry.filename
                yield name, data


def git(*args, data=None):
    return subprocess.check_output(["git", *args], input=data, text=False).decode().strip()


def publish(images, run):
    # A parentless first commit keeps screenshots out of every source branch.
    entries = []
    for name, data in sorted(images.items()):
        blob = git("hash-object", "-w", "--stdin", data=data)
        entries.append(f"100644 blob {blob}\t{name}\n")
    tree = git("mktree", data="".join(entries).encode())
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    # Two PRs can finish together. Retry only if another publisher advanced the ref.
    for attempt in range(3):
        parent = git("ls-remote", "origin", BRANCH).split()[:1]
        args = []
        if parent:
            git("fetch", "--depth=1", "--no-tags", "origin", BRANCH)
            args = ["-p", "FETCH_HEAD"]
        commit = git("commit-tree", tree, *args, "-m", f"{run['name']} {run['head_sha']}")
        try:
            git("push", "origin", f"{commit}:{BRANCH}")
            return commit
        except subprocess.CalledProcessError:
            if attempt == 2 or git("ls-remote", "origin", BRANCH).split()[:1] == parent:
                raise


def baseline(run, base):
    # A different PR, or an earlier attempt on the same PR, is not a base-branch snapshot.
    previews = api("commits?sha=ui-previews&per_page=100")
    revisions = {}
    for item in previews:
        prefix, _, sha = item["commit"]["message"].rpartition(" ")
        if prefix == run["name"]:
            revisions.setdefault(sha, item["sha"])
    for item in api(f"commits?sha={base}&per_page=100"):
        sha = item["sha"]
        if sha in revisions:
            return sha, revisions[sha]
    return None


def changed_files(before, after, files, touched):
    git("fetch", "--depth=1", "--no-tags", "--no-filter", "origin", before)
    diff = git("diff", "--name-status", "--no-renames", before, after)
    for line in diff.splitlines():
        status, name = line.split("\t", 1)
        if status == "M":
            previous = subprocess.check_output(["git", "show", f"{before}:{name}"])
            if not visible_change(previous, files[name]):
                continue
        elif ("site" if PAGE.fullmatch(name) else "desktop") not in touched:
            # A newly supported capture format can expose older pages with no change in this PR.
            continue
        yield name, status


def section(run, native, base, touched):
    files = {}
    links = []
    for artifact in api(f"actions/runs/{run['id']}/artifacts")["artifacts"]:
        kind, _, revision = artifact["name"].rpartition("-")
        if kind not in (("ui-artifacts",) if native else ("gallery", "website")):
            continue
        if not re.fullmatch(r"[0-9a-f]{40}", revision) or (not native and revision != run["head_sha"]):
            continue
        link = f"{run['html_url']}/artifacts/{artifact['id']}"
        links.append(f"[{kind}，{revision[:8]}]({link})")
        files.update(screenshots(artifact, kind))
    if not files:
        raise RuntimeError("CI did not produce review screenshots")
    commit = publish(files, run)
    root = f"https://raw.githubusercontent.com/{REPO}"
    origin = f"{root}/{commit}"
    title = "Windows 桌面" if native else "官网与客户端回放"
    if previous := baseline(run, base):
        sha, before = previous
        changes = list(changed_files(before, commit, files, touched))
        reference = f"[{sha[:8]}](https://github.com/{REPO}/commit/{sha})"
        summary = f"**{title}**，对比 {reference}"
        if changes:
            summary += f"，{len(changes)} 项待查看\n\n" + comparisons(f"{root}/{before}", origin, changes, files)
        else:
            summary += "，未发现明显变化"
    else:
        summary = f"**{title}**，目标分支暂无可比截图，请查看下方全量预览。"
    full = "\n\n".join([f"**{title}**，" + "，".join(links), gallery(origin, files, native)])
    return summary, full


def main():
    run = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["workflow_run"]
    if run["path"] not in (".github/workflows/native-ci.yml", ".github/workflows/website-ci.yml"):
        return
    native = run["path"].endswith("/native-ci.yml")
    sha = run["head_sha"]
    for pr in api("pulls?state=open&per_page=100"):
        if pr["head"]["sha"] != sha or pr["head"]["repo"]["id"] != run["head_repository"]["id"]:
            continue
        number = pr["number"]
        files = subprocess.check_output(
            ["gh", "api", "--paginate", f"{ROOT}/pulls/{number}/files", "--jq", ".[].filename"], text=True
        ).splitlines()
        touched = {
            area for area, paths in (("desktop", DESKTOP), ("site", SITE))
            if any(f.startswith(paths) and not f.endswith(".md") for f in files)
        }
        if not touched or (native and "desktop" not in touched):
            continue
        changes, full = section(run, native, pr["base"]["sha"], touched)
        heading = f"{MARKER}\n## 界面审阅 [`{sha[:8]}`](https://github.com/{REPO}/commit/{sha})"
        comments = api(f"issues/{number}/comments?per_page=100")
        old = next(
            (c for c in comments if c["user"]["login"] == "github-actions[bot]" and c["body"].startswith(MARKER)), None
        )
        body = comment(heading, old["body"] if old else "", "native" if native else "web", changes, full)
        current = api(f"pulls/{number}")
        if current["state"] != "open" or current["head"]["sha"] != sha:
            continue
        endpoint = f"issues/comments/{old['id']}" if old else f"issues/{number}/comments"
        print(api(endpoint, "PATCH" if old else "POST", body=body)["html_url"])


if __name__ == "__main__":
    main()
