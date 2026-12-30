"""Preview or explicitly initialize a newly provisioned backend. Never called by CD."""
import argparse
import json
import shlex

from target import ROOT, target


def plan():
    products = json.loads((ROOT / "initial-products.json").read_text(encoding="utf-8"))
    seeds = list(target["seeds"])
    effective = next(s["data"]["effectiveAt"] for s in seeds if s["key"] == "signup")
    for product, amount in zip(products, target["pricesFen"], strict=True):
        key = product["id"]
        endpoint = f"catalog/products/{key}"
        seeds.append({
            "key": key, "version": 1, "method": "PUT", "endpoint": endpoint,
            "data": {"kind": "pack", "active": True, "name": product["name"], "reason": "首次上架"},
        })
        seeds.append({
            "key": key + "-quote", "version": 1, "method": "POST", "endpoint": endpoint + "/quotes",
            "data": {"amount": amount, "currency": "CNY", "version": 1, "credits": product["credits"],
                     "validDays": product["validDays"], "effectiveAt": effective, "reason": "首发报价"},
        })
    return {**{k: target[k] for k in ("name", "zone", "api", "initialRegistration")}, "seeds": seeds}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write initial settings on the selected host")
    args = parser.parse_args()
    data = json.dumps(plan(), ensure_ascii=False, indent=2)
    if not args.apply:
        print(data)
        return
    from delivery import command

    script = (ROOT / "host/seed.py").read_text(encoding="utf-8")
    print(command(f"""systemd-run --wait --pipe --collect --quiet -p EnvironmentFile=/etc/xenix/backend.env \\
  /usr/bin/python3 -c {shlex.quote(script)} <<'INPUT'
{data}
INPUT"""))


if __name__ == "__main__":
    main()
