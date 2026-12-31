"""Run the native checkout against this job's API, gateway and disposable Postgres."""
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import signal
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import Request, urlopen
from uuid import uuid4

from cryptography.hazmat.primitives import serialization as pem
from cryptography.hazmat.primitives.asymmetric import rsa

from desktop_environment import notice_revision

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "infra/consumer"
SERVICES = ROOT / "backend/dist/services"
sys.path.insert(0, str(INFRA / "ops"))
from gateway_binary import verified_binary
from gateway_policy import prepare


def encoded(value):
    return base64.b64encode(value).decode()


@contextmanager
def running(command, env, probe, ca=None):
    context = ssl.create_default_context(cafile=ca) if ca else None
    with subprocess.Popen(command, env=env, start_new_session=True) as proc:
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError(f"{command[0]} exited with {proc.returncode} waiting for {probe}")
                try:
                    with urlopen(probe, timeout=1, context=context):
                        break
                except OSError as error:
                    last_error = error
                    time.sleep(0.1)
            else:
                raise TimeoutError(probe) from last_error
            yield
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)


def seed(origin, token, catalog):
    def submit(method, path, **body):
        data = json.dumps(dict(body, reason="自动化测试")).encode()
        req = Request(origin + "/v1/admin/" + path, data, {
            "Authorization": "Bearer " + token, "Content-Type": "application/json",
            "Idempotency-Key": str(uuid4()),
        }, method=method)
        with urlopen(req, timeout=10) as response:
            return json.load(response)

    current = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    submit("POST", "credit-grant-policies", plan="signup", credits=catalog["signup"],
           expiresAfterSeconds=14 * 86400, effectiveAt=current, version=1)
    offers = []
    for item in catalog["packs"]:
        path = "catalog/products/" + item["id"]
        submit("PUT", path, kind="pack", name=item["name"], active=True)
        quote = submit("POST", path + "/quotes", currency="CNY", amount=item["amount"],
                       credits=item["credits"], validDays=365, effectiveAt=current, version=1)
        # Exercise the actual QR encoder, without linking a disposable order to a merchant.
        offers.append(quote["id"] + ":" + uuid4().hex)
    return ",".join(offers)


def gateway_files(tmp):
    spec = json.loads((INFRA / "gateway-runtime.json").read_text())["binaries"]["agentgateway"]
    binary = tmp / "agentgateway"
    binary.write_bytes(verified_binary("agentgateway", spec))
    binary.chmod(0o700)
    policy = json.loads((INFRA / "gateway.json").read_text())
    # Exercise the primary provider explicitly. An alternate cannot hide a broken primary.
    policy["chat"].pop("pool", None)
    provider = {"bailian": os.environ["BAILIAN_API_KEY"], "model-base": os.environ["BAILIAN_BASE_URL"]}
    key = secrets.token_bytes(32)
    _, snapshot, catalog = prepare(policy, provider.__getitem__, key)
    (tmp / "catalog.json").write_text(catalog)
    (tmp / "gateway.sealed").write_text(snapshot)
    return dict(AGENTGATEWAY_BIN=str(binary), GATEWAY_CONFIG_KEY=encoded(key))


def ledger_proxy(tmp):
    cert = tmp / "ledger.crt"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", tmp / "ledger.key", "-out", cert], check=True)
    (tmp / "nginx.conf").write_text(f"""
daemon off;
pid {tmp}/nginx.pid;
error_log stderr;
events {{}}
http {{
    log_format ledger escape=json '{{"event":"xenix.proxy","at":"$time_iso8601","path":"$uri",'
        '"status":$status,"elapsed":$request_time,"upstream":"$upstream_status","upstream_s":"$upstream_response_time",'
        '"requestId":"$http_x_request_id"}}';
    access_log /dev/stdout ledger;
    server {{
        listen 127.0.0.1:8789 ssl;
        ssl_certificate {cert};
        ssl_certificate_key {tmp}/ledger.key;
        location = /gateway-config {{ alias {tmp}/gateway.sealed; }}
        location / {{ proxy_pass http://127.0.0.1:8790; }}
    }}
}}
""")
    return dict(LEDGER_HOST="127.0.0.1", LEDGER_TLS_NAME="localhost", NODE_EXTRA_CA_CERTS=str(cert))


def run(tmp):
    required = ("CONSUMER_IMAP_PASSWORD", "EMAIL_WORKER_SECRET", "BAILIAN_API_KEY")
    if missing := [name for name in required if not os.environ.get(name)]:
        raise SystemExit("Missing journey credentials: " + ", ".join(missing))
    catalog = json.loads((ROOT / "tests/fixtures/consumer/catalog.json").read_text())
    host = "127.0.0.1"
    origin, gateway = f"http://{host}:8788", f"http://{host}:9000"
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    shared = dict(PATH=os.environ["PATH"], HOME=str(tmp), TMPDIR=str(tmp),
                  LEDGER_SERVICE_SECRET=secrets.token_urlsafe(48), EMBEDDING_DIMENSIONS="1024",
                  EMBEDDING_PROFILE="aliyun-text-embedding-v4-1024", AI_TIMEOUT_MS="600000")
    backend = dict(shared, XENIX_TRACE_STDOUT="true", DATABASE_URL=os.environ["JOURNEY_DATABASE_URL"], AUTH_PUBLIC_ORIGIN="https://localhost",
                   AUTH_SECRET=secrets.token_urlsafe(48), ADMIN_TOKEN=secrets.token_urlsafe(48),
                   ADMIN_ACTOR="journey", EMAIL_PROVIDER="worker", EMAIL_WORKER_URL=os.environ["EMAIL_WORKER_URL"],
                   EMAIL_WORKER_SECRET=os.environ["EMAIL_WORKER_SECRET"], GATEWAY_CATALOG_FILE=str(tmp / "catalog.json"),
                   GATEWAY_SIGNING_KEY=encoded(signing.private_bytes(pem.Encoding.PEM, pem.PrivateFormat.PKCS8, pem.NoEncryption())))
    edge = dict(shared, **gateway_files(tmp), **ledger_proxy(tmp), NODE_DEBUG="xenix-voice",
                GATEWAY_VERIFY_KEY=encoded(signing.public_key().public_bytes(pem.Encoding.PEM, pem.PublicFormat.SubjectPublicKeyInfo)))
    api = ["node", SERVICES / "server.mjs"]
    with running(api, backend, origin + "/healthz"):
        offers = seed(origin, backend["ADMIN_TOKEN"], catalog)
        domain = os.environ["CONSUMER_IMAP_ADDRESS"].rsplit("@", 1)[1].lower()
        subprocess.run(["psql", "-X", backend["DATABASE_URL"], "-v", "ON_ERROR_STOP=1", "-v", "domain=" + domain],
                       input="""insert into registration_policy ("singleAccountPerDevice", "emailDomains")
                                values (true, array[:'domain']);""", text=True, check=True)
    backend.update(JINSHUJU_MERCHANT="journey", JINSHUJU_OFFERS=offers, JINSHUJU_POLLING="true", JINSHUJU_ACCEPT_NEW="true")
    client = {k: v for k, v in os.environ.items() if k not in {"EMAIL_WORKER_SECRET", "BAILIAN_API_KEY", "JOURNEY_DATABASE_URL"}}
    scope = catalog["purchaseScope"]
    revision = notice_revision(scope)
    client.update(XENIX_CONSUMER_NOTICE=revision, XENIX_CONSUMER_PURCHASE_SCOPE=scope)
    # On hosted runners an overseas connection can need a TCP retransmit
    # before Node tries the next address. Keep the service's handshake deadline.
    edge_command = ["node", "--network-family-autoselection-attempt-timeout=2000", SERVICES / "edge.mjs"]
    with (
        running(api, backend, origin + "/healthz"),
        running(["nginx", "-p", tmp, "-c", tmp / "nginx.conf"], shared, "https://localhost:8789/gateway-config", tmp / "ledger.crt"),
        running(edge_command, edge, gateway + "/healthz"),
    ):
        subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-s", "--tb=long", "--log-cli-level=WARNING", "-p", "no:randomly",
                        "tests/runtime/consumer_live.py"], env=client, check=True)

    # Only the runner can inspect this job's disposable database. The desktop has no DB credentials.
    query = "SELECT action, revision FROM notice_receipts ORDER BY action"
    receipts = subprocess.check_output(["psql", "-XAt", backend["DATABASE_URL"], "-c", query], text=True)
    if receipts.splitlines() != [f"login|{revision}", f"login|{revision}", f"order|{revision}"]:
        raise RuntimeError(f"Expected notice revision {revision} twice for login and once for order, received {receipts!r}")
    print("JOURNEY 两次登录和一笔订单均记录了本次条款展示版本")
    feedback = """SELECT count(*) FROM response_events e WHERE e.action = 'completed'
        AND length(e.response->>'prompt') > 0 AND length(e.response->>'answer') > 0
        AND EXISTS (SELECT FROM ai_requests a WHERE a."turnId" = e."turnId"
                    AND a."accountId" = e."accountId" AND a.operation = 'chat' AND a.state = 'settled')"""
    linked = subprocess.check_output(["psql", "-XAt", backend["DATABASE_URL"], "-c", feedback], text=True)
    if int(linked) != 3:
        raise RuntimeError(f"三次分析中有 {linked.strip()} 次能关联到已结算请求和回答正文")
    print("JOURNEY 三次分析的回答正文均可关联到各自的已结算请求")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        run(Path(folder))
