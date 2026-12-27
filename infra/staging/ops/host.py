import base64
import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from delivery import command, deliver, priv

cert = priv / "tls/certificates/xenix-stg-ai.hadream.ltd.crt"


def jinshuju_settings(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values = json.loads(path.read_text())
    if not isinstance(values, dict) or set(values) != {"form", "merchant", "quoteId", "acceptNew"}:
        raise ValueError("Expected one Jinshuju form, merchant ID, quote ID and explicit acceptance switch")
    # Only these values may enter the systemd environment file.
    if not all(isinstance(values[k], str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", values[k]) for k in ("form", "merchant")):
        raise ValueError("Invalid Jinshuju form or merchant identifier")
    quote = values["quoteId"]
    if not isinstance(quote, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", quote):
        raise ValueError("Invalid Jinshuju quote ID")
    if not isinstance(values["acceptNew"], bool):
        raise ValueError("Jinshuju acceptNew must be a boolean")
    return {
        "JINSHUJU_FORM": values["form"],
        "JINSHUJU_MERCHANT": values["merchant"],
        "JINSHUJU_QUOTE_ID": quote,
        "JINSHUJU_ACCEPT_NEW": "true" if values["acceptNew"] else "false",
    }


def config():
    signing = (priv / "jwt-private.pem").read_bytes()
    expected = serialization.load_pem_public_key((priv / "jwt-public.pem").read_bytes())
    actual = serialization.load_pem_private_key(signing, password=None).public_key()
    if actual.public_numbers() != expected.public_numbers():
        raise ValueError("Backend and gateway JWT deployment keys do not match")
    pub = serialization.load_pem_private_key((priv / "mailbox.pem").read_bytes(), password=None).public_key()
    key = base64.b64encode(
        pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).decode()
    attrs = {
        "NODE_ENV": "production",
        "XENIX_OTLP_TRACES_ENDPOINT": "http://127.0.0.1:4318/v1/traces",
        "XENIX_ENVIRONMENT": "staging",
        "AUTH_PUBLIC_ORIGIN": "https://xenix-stg.hadream.ltd",
        "EMAIL_PROVIDER": "staging-mailbox",
        "SMS_PROVIDER": "staging-pnvs",
        "SMS_DAILY_LIMIT": "5",
        "STAGING_SMS_RECIPIENT_MAC": (priv / "sms-recipient.mac").read_text().strip(),
        "STAGING_MAILBOX_KEY": key,
        "STAGING_EMAIL_RECIPIENT": (priv / "email-recipient").read_text().strip(),
        "STAGING_EMAIL_SECRET": (priv / "email-service").read_text().strip(),
        "HOST": "127.0.0.1",
        "TRUST_LOCAL_PROXY": "true",
        "PORT": "8788",
        "DATABASE_URL": "postgresql://xenix@localhost/xenix?host=%2Fvar%2Frun%2Fpostgresql",
        "AUTH_SECRET": (priv / "auth").read_text().strip(),
        "GATEWAY_CATALOG_FILE": "/opt/xenix/chat-models.json",
        "GATEWAY_SIGNING_KEY": base64.b64encode(signing).decode(),
        "ADMIN_ACTOR": "xenix-staging-ops",
        "ADMIN_TOKEN": (priv / "admin").read_text().strip(),
        "WALLET_RECOVERY_INTERVAL_MS": "30000",
    }
    attrs.update(shared())
    attrs.update(jinshuju_settings(priv / "jinshuju.json"))
    return "".join(k + "=" + v + "\n" for k, v in attrs.items()).encode()


def shared():
    return dict(
        LEDGER_SERVICE_SECRET=(priv / "ledger").read_text().strip(),
        EMBEDDING_DIMENSIONS="1024",
        EMBEDDING_PROFILE="aliyun-text-embedding-v4-1024",
        AI_TIMEOUT_MS="600000",
    )


def deploy():
    src = Path(__file__).resolve().parents[3]
    host = src / "infra/staging/host"
    release = src / "backend/dist/staging"
    archive = io.BytesIO()

    def add(name, body):
        e = tarfile.TarInfo(name)
        e.mode = 0o644
        e.size = len(body)
        tar.addfile(e, io.BytesIO(body))

    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        md = hashlib.sha256()
        for p in ("server.mjs", "migrate.mjs", "review.mjs"):
            raw = (release / p).read_bytes()
            md.update(raw)
            add("app/dist/" + p, raw)
        for p in sorted((src / "backend/drizzle").rglob("*")):
            if p.is_file() and p.suffix in (".json", ".sql"):
                md.update(p.read_bytes())
                add("app/" + str(p.relative_to(src / "backend")), p.read_bytes())
        add("release-id", md.hexdigest()[:16].encode())
        add("fullchain.pem", cert.read_bytes())
        add("tls.key", cert.with_suffix(".key").read_bytes())
        add("backend.env", config() + b"XENIX_REVISION=" + md.hexdigest()[:16].encode() + b"\n")
        add("analytics.sql", (src / "analytics/consumer.sql").read_bytes())
        for n in ("nginx.conf", "xenix.service"):
            add(n, (host / n).read_bytes())
    deliver(archive.getvalue())
    print(command((host / "install.sh").read_text()).splitlines()[-1])


if __name__ == "__main__":
    deploy()
