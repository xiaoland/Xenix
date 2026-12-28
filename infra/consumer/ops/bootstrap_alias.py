"""Bind a pre-existing gateway domain to a snapshot of its current code. Run once per target."""
import logging
import sys

from fc import c, dom, fn, m
from fc_release import ALIAS, active_version, publish_version


def bootstrap():
    routes = c.get_custom_domain(dom).body.route_config
    if len(routes.routes) != 1 or routes.routes[0].function_name != fn:
        raise ValueError("Expected the gateway's single function route")
    route = routes.routes[0]
    if route.qualifier == ALIAS:
        return active_version(c)
    if route.qualifier != "LATEST":
        raise ValueError("Do not overwrite another version or alias")
    try:
        version = active_version(c)
    except Exception as exc:
        if getattr(exc, "code", None) != "AliasNotFound":
            raise
        version = publish_version(c, "Snapshot before switching from LATEST")
        c.create_alias(fn, m.CreateAliasRequest(body=m.CreateAliasInput(alias_name=ALIAS, version_id=version)))
    current = c.get_function(fn, m.GetFunctionRequest()).body
    previous = c.get_function(fn, m.GetFunctionRequest(qualifier=version)).body
    live, snapshot = current.to_map(), previous.to_map()
    for field in ("codeChecksum", "environmentVariables", "customRuntimeConfig", "layers", "vpcConfig",
                  "runtime", "cpu", "memorySize", "instanceConcurrency", "timeout"):
        if live.get(field) != snapshot.get(field):
            raise ValueError("Snapshot is out of date")
    route.qualifier = ALIAS
    c.update_custom_domain(dom, m.UpdateCustomDomainRequest(body=m.UpdateCustomDomainInput(route_config=routes)))
    if c.get_custom_domain(dom).body.route_config.routes[0].qualifier != ALIAS:
        raise RuntimeError("Domain alias not active")
    return version


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        print("Serving FC snapshot", bootstrap())
    except Exception as exc:
        print("FC bootstrap failed", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
