"""Publish selected screenshots from CI without checking out the pull request."""

import io
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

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
    "website": r"(?:home|gallery|enterprise|legal-[a-z]+)-[0-9]+\.png",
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
                name = match[match.lastindex] + ".png" if match.lastindex else entry.filename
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
            return f"https://raw.githubusercontent.com/{REPO}/{commit}"
        except subprocess.CalledProcessError:
            if attempt == 2 or git("ls-remote", "origin", BRANCH).split()[:1] == parent:
                raise


def section(run, native):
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
    origin = publish(files, run)

    def image(name):
        return f'<a href="{origin}/{name}"><img src="{origin}/{name}" alt="{name}" width="320"></a>'

    title = "Windows 合并候选，场景截图" if native else "官网桌面与手机，Windows 客户端回放"
    body = [f"### {title}", "，".join(links)]
    groups = (
        {"桌面场景": sorted(files)}
        if native
        else {
            "首页、企业版与软件截图": sorted(f for f in files if f.startswith(("home-", "enterprise-", "gallery-"))),
            "条款与隐私": sorted(f for f in files if f.startswith("legal-")),
            "客户端录屏": sorted(f for f in files if f.endswith("-motion.png")),
            "客户端截图": sorted(
                f for f in files if not f.startswith(("home-", "enterprise-", "gallery-", "legal-")) and not f.endswith("-motion.png")
            ),
        }
    )
    # Show a preview in the conversation, keep full-page captures and the rest behind disclosures.
    cover = (
        ("chat.mixed-timeline.png", "jobs.session-and-global.png")
        if native
        else ("distribution-motion.png", "value-motion.png")
    )
    previews = [image(name) for name in cover if name in files]
    if previews:
        body.append(" ".join(previews))
    for label, names in groups.items():
        if names:
            body.append(
                f"<details><summary>{label}（{len(names)}）</summary>\n\n"
                + "\n".join(map(image, names))
                + "\n\n</details>"
            )
    return f"<!-- ui:{int(native)} -->\n" + "\n\n".join(body)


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
        paths = DESKTOP if native else SITE + DESKTOP
        if not any(f.startswith(paths) and not f.endswith(".md") for f in files):
            continue
        block = section(run, native)
        heading = f"{MARKER}\n## 界面审阅，提交 `{sha}`"
        comments = api(f"issues/{number}/comments?per_page=100")
        old = next(
            (c for c in comments if c["user"]["login"] == "github-actions[bot]" and c["body"].startswith(MARKER)), None
        )
        sections = {}
        if old and old["body"].startswith(heading):
            for part in old["body"].split("\n\n<!-- ui:")[1:]:
                sections[part.startswith("1")] = "<!-- ui:" + part
        sections[native] = block
        body = "\n\n".join([heading, *(sections[k] for k in sorted(sections))])
        current = api(f"pulls/{number}")
        if current["state"] != "open" or current["head"]["sha"] != sha:
            continue
        endpoint = f"issues/comments/{old['id']}" if old else f"issues/{number}/comments"
        print(api(endpoint, "PATCH" if old else "POST", body=body)["html_url"])


if __name__ == "__main__":
    main()
