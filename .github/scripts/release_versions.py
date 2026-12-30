"""Report independent versions changed in the merged Version PR."""
import json
import os
import subprocess
import tomllib


def version(ref, file):
    raw = subprocess.check_output(["git", "show", f"{ref}:{file}"]).decode()
    if file.endswith(".toml"):
        return tomllib.loads(raw)["project"]["version"]
    return json.loads(raw).get("version")


def changed(base, head, file):
    before, after = version(base, file), version(head, file)
    return after if before != after else None


def main():
    head = os.environ["GITHUB_SHA"]
    before = head + "^1"
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        if changed(before, head, "backend/package.json"):
            print("backend=true", file=output)
        for unit, path in (("desktop", "pyproject.toml"), ("website", "website/package.json")):
            release = changed(before, head, path)
            if release:
                print(f"{unit}={release}", file=output)


if __name__ == "__main__":
    main()
