"""Compare or apply Xenix cost attribution for resources outside the Terraform provider."""
import argparse
import json
import subprocess

from locations import state
from target import ROOT, name, region


def api(service, action, *flags, **params):
    args = [item for k, value in params.items() for item in ("--" + k, str(value))]
    return json.loads(subprocess.check_output(["aliyun", service, action, *flags, *args]))


def related_resources(app, resources, distribution):
    # Use the actual instance and disk IDs. Other projects may use the same region and account.
    interfaces = api("ecs", "DescribeNetworkInterfaces", "--region", region, InstanceId=app["id"])
    for nic in interfaces["NetworkInterfaceSets"]["NetworkInterfaceSet"]:
        if nic["Type"] == "Primary":
            yield "ecs", "eni", region, nic["NetworkInterfaceId"], name, "backend"
    page = 1
    while True:
        snapshots = api("ecs", "DescribeSnapshots", "--region", region, DiskId=app["system_disk_id"],
                        PageSize=100, PageNumber=page)
        for item in snapshots["Snapshots"]["Snapshot"]:
            if item["SourceDiskId"] == app["system_disk_id"]:
                yield "ecs", "snapshot", region, item["SnapshotId"], name, "backup"
        if page * 100 >= snapshots["TotalCount"]:
            break
        page += 1
    for row in resources:
        if row["type"] == "alicloud_ecs_command":
            for item in row["instances"]:
                yield "ecs", "command", region, item["attributes"]["id"], name, "delivery"
    yield "oss", "bucket", distribution["region"], distribution["bucket"], "shared", "delivery"


def changes(actual, tags, group, default):
    if actual["acs:rm:rgId"] not in {group, default}:
        raise ValueError("Resource belongs to a different resource group")
    for key in ("Project", "Environment"):
        if actual.get(key, tags[key]) != tags[key]:
            raise ValueError("Conflicting cost attribution: " + key)
    return actual["acs:rm:rgId"] != group, {k: v for k, v in tags.items() if actual.get(k) != v}


def reconcile(resource, project, account, group, default, apply):
    service, kind, location, resource_id, environment, component = resource
    arn = f"arn:acs:{service}:{location}:{account}:{kind}/{resource_id}"
    params = {"RegionId": location, "ResourceARN.1": arn}
    row, = api("tag", "ListTagResources", **params)["TagResources"]
    tags = dict(Project=project, Environment=environment, Component=component)
    move, delta = changes({t["Key"]: t["Value"] for t in row["Tags"]}, tags, group, default)
    if not move and not delta:
        return False
    print(location, kind, resource_id, "move" if move else "", delta)
    if apply:
        if move:
            data = dict(Service=service, ResourceType=kind, ResourceId=resource_id, RegionId=location)
            result, = api("resourcemanager", "MoveResources", "--method", "POST", "--force",
                          ResourceGroupId=group, **{"Resources.1." + k: v for k, v in data.items()})["Responses"]
            if result["Status"] != "SUCCESS":
                raise RuntimeError("Unable to move " + kind + ": " + result["Status"])
        if delta:
            api("tag", "TagResources", "--force", **params, Tags=json.dumps(delta))
    return True


def gateway(project, group, default, apply):
    from fc import c, fn, m
    current = c.get_function(fn, m.GetFunctionRequest()).body.resource_group_id
    items = c.list_tag_resources(m.ListTagResourcesRequest(resource_type="function", resource_id=[fn]))
    actual = {t.tag_key: t.tag_value for t in items.body.tag_resources or []}
    actual["acs:rm:rgId"] = current
    tags = dict(Project=project, Environment=name, Component="gateway")
    move, delta = changes(actual, tags, group, default)
    if move or delta:
        print(region, "function", fn, "move" if move else "", delta)
        if apply and move:
            c.change_resource_group(m.ChangeResourceGroupRequest(body=m.ChangeResourceGroupInput(
                new_resource_group_id=group, resource_id=fn, resource_type="function")))
        if apply and delta:
            c.tag_resources(m.TagResourcesRequest(body=m.TagResourcesInput(
                resource_id=[fn], resource_type="function", tag=[m.Tag(key=k, value=v) for k, v in delta.items()])))
    return bool(move or delta)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    costs = json.loads((ROOT / "costs.json").read_text())
    groups = api("resourcemanager", "ListResourceGroups", PageSize=100)["ResourceGroups"]["ResourceGroup"]
    ids = {g["Name"]: g["Id"] for g in groups if g["Status"] == "OK"}
    group, default = ids[costs["group"]], ids["default"]
    account = api("sts", "GetCallerIdentity")["AccountId"]
    resources = json.loads((state / "cloud/terraform.tfstate").read_text())["resources"]
    instance, = [i["attributes"] for r in resources if r["type"] == "alicloud_instance" and r["name"] == "app"
                 for i in r["instances"]]
    if instance["tags"]["Environment"] != name or instance["tags"]["Project"] != costs["project"]:
        raise SystemExit("Check XENIX_TARGET and apply the deployment Terraform tags first")
    count = sum(reconcile(item, costs["project"], account, group, default, args.apply)
                for item in related_resources(instance, resources, costs["distribution"]))
    count += gateway(costs["project"], group, default, args.apply)
    print("Changed" if args.apply else "Pending", count)


if __name__ == "__main__":
    main()
