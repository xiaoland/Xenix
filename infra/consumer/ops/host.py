from target import gateway_domain, name, target, settings, render
import base64
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from delivery import command, deliver, priv

cert = priv / "tls/certificates" / (gateway_domain + ".crt")


def jinshuju_settings(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values = json.loads(path.read_text())
    if not isinstance(values, dict) or set(values) not in (
        {"merchant", "offers", "acceptNew"}, {"merchant", "form", "quoteId", "acceptNew"}
    ):
        raise ValueError("Expected a Jinshuju merchant, quote-to-form bindings and an explicit acceptance switch")
    if not isinstance(values["acceptNew"], bool):
        raise ValueError("Jinshuju acceptNew must be a boolean")
    # Only these values may enter the systemd environment file.
    def identifier(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None

    if not identifier(values["merchant"]):
        raise ValueError("Invalid Jinshuju merchant identifier")
    offers = values["offers"] if "offers" in values else [{"quoteId": values["quoteId"], "form": values["form"]}]
    if not isinstance(offers, list) or not offers:
        raise ValueError("Expected at least one Jinshuju offer")
    bindings: dict[str, str] = {}
    for offer in offers:
        if not isinstance(offer, dict) or set(offer) != {"quoteId", "form"} or not identifier(offer["form"]):
            raise ValueError("Invalid Jinshuju offer")
        quote = offer["quoteId"]
        if not isinstance(quote, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", quote):
            raise ValueError("Invalid Jinshuju quote ID")
        if quote in bindings or offer["form"] in bindings.values():
            raise ValueError("Quote IDs and form identifiers must be unique")
        bindings[quote] = offer["form"]
    settings = {
        "JINSHUJU_MERCHANT": values["merchant"],
        "JINSHUJU_OFFERS": ",".join(f"{quote}:{form}" for quote, form in bindings.items()),
        "JINSHUJU_ACCEPT_NEW": "true" if values["acceptNew"] else "false",
    }
    key_path = path.with_name("jinshuju-paid-key")
    if key_path.exists():
        key = key_path.read_text().strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key):
            raise ValueError("Expected a dedicated paid webhook key")
        settings["JINSHUJU_PAID_WEBHOOK_KEY"] = key
    else:
        settings["JINSHUJU_POLLING"] = "true"
    return settings


def billing_key_id():
    raw = subprocess.check_output(
        ["aliyun", "modelstudio", "ListApiKeys", "--region", target["delivery"]["BAILIAN_REGION"], "--description", target["providerKey"]]
    )
    items = json.loads(raw)["apiKeys"]
    key, = [k for k in items if k["description"] == target["providerKey"] and not k["disabled"]]
    masked = key["apiKeyValue"]
    actual = (priv / "bailian").read_text().strip()
    if not (actual.startswith(masked.split("*")[0]) and actual.endswith(masked.split("*")[-1])):
        raise ValueError("Incorrect account")
    return str(key["apiKeyId"])


def config():
    signing = (priv / "jwt-private.pem").read_bytes()
    expected = serialization.load_pem_public_key((priv / "jwt-public.pem").read_bytes())
    actual = serialization.load_pem_private_key(signing, password=None).public_key()
    if actual.public_numbers() != expected.public_numbers():
        raise ValueError("Backend and gateway JWT deployment keys do not match")
    deepseek = (Path.home() / ".local/state/xenix/providers/deepseek" / target["providerKey"]).read_text().strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", deepseek):
        raise ValueError("Invalid DeepSeek key")
    attrs = {
        "NODE_ENV": "production",
        "XENIX_OTLP_TRACES_ENDPOINT": "http://127.0.0.1:4318/v1/traces",
        **settings(),
        "EMAIL_WORKER_SECRET": (priv / "email-service").read_text().strip(),
        "HOST": "127.0.0.1",
        "TRUST_LOCAL_PROXY": "true",
        "PORT": "8788",
        "DATABASE_URL": "postgresql://xenix@localhost/xenix?host=%2Fvar%2Frun%2Fpostgresql",
        "AUTH_SECRET": (priv / "auth").read_text().strip(),
        "BAILIAN_COST_KEY_ID": billing_key_id(),
        "DEEPSEEK_BALANCE_KEY": deepseek,
        "GATEWAY_CATALOG_FILE": "/opt/xenix/chat-models.json",
        "GATEWAY_SIGNING_KEY": base64.b64encode(signing).decode(),
        "ADMIN_ACTOR": f"xenix-{name}-ops",
        "ADMIN_TOKEN": (priv / "admin").read_text().strip(),
        "WALLET_RECOVERY_INTERVAL_MS": "30000",
    }
    if target["rehearsal"]:
        pub = serialization.load_pem_private_key((priv / "mailbox.pem").read_bytes(), password=None).public_key()
        key = base64.b64encode(
            pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        ).decode()
        attrs.update(SMS_RECIPIENT_MAC=(priv / "sms-recipient.mac").read_text().strip(),
                     MAILBOX_PUBLIC_KEY=key, EMAIL_RECIPIENT=(priv / "email-recipient").read_text().strip())
    else:
        attrs["SMS_DAILY_LIMIT"] = str(int((priv / "sms-daily-limit").read_text()))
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
    host = src / "infra/consumer/host"
    release = src / "backend/dist/services"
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
            add(n, render(host / n))
    deliver(archive.getvalue())
    print(command(render(host / "install.sh").decode()).splitlines()[-1])


if __name__ == "__main__":
    deploy()
