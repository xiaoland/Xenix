"""Immutable FC runtime layers and code-only gateway packages shared by CD and recovery."""
import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile
from urllib.request import urlopen
import zipfile

from alibabacloud_fc20230330 import models as fc

from target import target

CONFIG = json.loads((Path(__file__).resolve().parents[1] / "gateway-runtime.json").read_text(encoding="utf-8"))
RUNTIME = CONFIG["runtime"]
BINARIES = CONFIG["binaries"]
FUNCTION = target["function"]
ALIAS = CONFIG["alias"]


def archive(path, data, mode):
    entry = zipfile.ZipInfo(path)
    entry.create_system = 3
    entry.external_attr = (0o100000 | mode) << 16
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as bundle:
        bundle.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return out.getvalue()


def layer_bundle(name, spec):
    with urlopen(spec["url"], timeout=120) as response:
        data = response.read(160 * 1024 * 1024)
    if "member" in spec:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as source:
            data = source.extractfile(spec["member"]).read()
    if hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError(f"Unexpected {name} binary")
    return archive("bin/" + name, data, 0o755)


def find_layer(client, name, description):
    cursor = None
    while True:
        try:
            page = client.list_layer_versions(name, fc.ListLayerVersionsRequest(limit=100, start_version=cursor)).body
        except Exception as error:
            if getattr(error, "code", None) == "LayerNotFound":
                return None
            raise
        for layer in page.layers or []:
            if layer.description == description and RUNTIME in (layer.compatible_runtime or []):
                return layer
        if not page.next_version:
            return None
        cursor = str(page.next_version)


def runtime_layers(client, account, source):
    """Publish only missing binaries. The hash identifies the bytes, not whatever version was uploaded last."""
    result = []
    for name, spec in BINARIES.items():
        layer_name = f"{FUNCTION}-{name}"
        description = f"bin/{name} sha256:{spec['sha256']}"
        layer = find_layer(client, layer_name, description)
        action = "reuse"
        if layer is None:
            action = "publish"
            code = source(name, layer_bundle(name, spec))
            body = fc.CreateLayerVersionInput(code=code, compatible_runtime=[RUNTIME], description=description)
            layer = client.create_layer_version(layer_name, fc.CreateLayerVersionRequest(body=body)).body
        if not layer.version or str(layer.acl) != "0":
            raise ValueError("Expected an exact private layer version")
        # FC can return an account placeholder. Bind only this account and this region.
        arn = f"acs:fc:{target['region']}:{account}:layers/{layer_name}/versions/{layer.version}"
        result.append(arn)
        print(f"FC {action} {name} {spec['version']} layer v{layer.version}", flush=True)
    return result


def gateway_input(code, layers):
    package = archive("edge.mjs", code, 0o644)
    print(f"FC application ZIP: {len(package)} bytes", flush=True)
    return fc.UpdateFunctionInput(
        code=fc.InputCodeLocation(zip_file=base64.b64encode(package).decode("ascii")),
        layers=layers,
        custom_runtime_config=fc.CustomRuntimeConfig(command=["/opt/bin/node"], args=["/code/edge.mjs"], port=9000),
    )


def publish_version(client, description):
    request = fc.PublishFunctionVersionRequest(body=fc.PublishVersionInput(description=description))
    version = client.publish_function_version(FUNCTION, request).body.version_id
    if not str(version).isdigit():
        raise ValueError("Expected a published FC version")
    return str(version)


def active_version(client):
    alias = client.get_alias(FUNCTION, ALIAS).body
    if alias.additional_version_weight or not str(alias.version_id).isdigit():
        raise ValueError("Expected a single published version on the serving alias")
    return str(alias.version_id)


def switch(client, version):
    if not str(version).isdigit():
        raise ValueError("Invalid FC version")
    request = fc.UpdateAliasRequest(body=fc.UpdateAliasInput(version_id=str(version)))
    client.update_alias(FUNCTION, ALIAS, request)
    if active_version(client) != str(version):
        raise RuntimeError("FC alias did not reach the intended version")
    print("FC active version", version, flush=True)
