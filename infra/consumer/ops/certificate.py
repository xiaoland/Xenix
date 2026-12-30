from target import name
import hashlib

from fc import c, dom, m, rt, status
from host import cert

crt = m.CertConfig(
    cert_name=f"xenix-{name}-" + hashlib.sha256(cert.read_bytes()).hexdigest()[:12],
    certificate=cert.read_text(),
    private_key=cert.with_suffix(".key").read_text(),
)
try:
    req = m.UpdateCustomDomainInput(protocol="HTTPS", cert_config=crt, route_config=rt)
    print("tls", c.update_custom_domain(dom, m.UpdateCustomDomainRequest(body=req)).status_code)
    status()
except Exception as e:
    raise SystemExit(getattr(e, "code", "certificate update failed")) from None
