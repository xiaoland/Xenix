"""Retain cloud error context without printing request credentials or shell arguments."""
import os
from pathlib import Path
import re
import subprocess
import sys
import traceback


def clean(text):
    for name in ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
                 "ALIBABA_CLOUD_SECURITY_TOKEN", "GH_TOKEN"):
        if value := os.getenv(name):
            text = text.replace(value, "[credential]")
    text = re.sub(r"(https?://[^\s?'\"<>]+)\?[^\s'\"<>]+", r"\1?[signed]", text)
    return re.sub(r"(?i)\b(bearer|authorization|security[_-]?token|access[_-]?key[_-]?secret)"
                  r"[\"':= ]+(?:[Bb]earer +)?[^,\s'\"}]+", r"\1 [credential]", text)


def report_error(label, exc):
    frames = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(exc.__traceback__)]
    if isinstance(exc, subprocess.CalledProcessError):
        message = f"exit={exc.returncode} {exc.stderr or ''}"
    else:
        message = str(exc)
    fields = {k: v for k in ("code", "status", "status_code", "request_id", "requestId")
              if (v := getattr(exc, k, None)) is not None}
    print(label, type(exc).__name__, clean(message), clean(str(fields)), " → ".join(frames), file=sys.stderr)
    if exc.__cause__:
        report_error("Caused by", exc.__cause__)
