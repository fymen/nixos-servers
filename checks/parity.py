"""Verify the initial split, without building systems or exposing hardware metadata."""
import hashlib
import json
import os
from pathlib import Path
import verify


def closure(drv):
    return set(verify.run("nix-store", "--query", "--requisites", drv, timeout=180).splitlines())


def payload(delta, drv):
    names = sorted(Path(p).name[33:] for p in delta)
    approved = ["source", "activate.drv", "etc.drv", "system-units.drv",
                "unit-comin-acceptance.service.drv", Path(drv).name[33:]]
    if names != sorted(approved):
        raise ValueError("unexplained build inputs")
    tree = next(Path(p) for p in delta if p.endswith("-source"))
    if any(p.is_symlink() for p in tree.rglob("*")):
        raise ValueError("unexpected link in service inputs")
    paths = {p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()}
    if paths != {"inventory/hosts.json", "scripts/doctor.py", "scripts/inventory.py", "scripts/comin_accept.py"}:
        raise ValueError("unexpected file set in service inputs")
    return tree


def validate(host, spec, before, after, expected):
    if before["checks"] != expected["checks"] or after["checks"] != before["checks"]:
        raise ValueError(f"{host} assertion set differs")
    if hashlib.sha256(before["drv"].encode()).hexdigest() != expected["drvSha256"]:
        raise ValueError(f"{host} unverified starting point")
    if before["drv"] == after["drv"]:
        print(host, "identical")
        return
    if not spec["useComin"]:
        raise ValueError(f"{host} unexpected system change")
    left, right = (closure(d["drv"]) for d in (before, after))
    old, new = payload(left-right, before["drv"]), payload(right-left, after["drv"])
    for path in (old / "scripts").iterdir():
        if path.read_bytes() != (new / "scripts" / path.name).read_bytes():
            raise ValueError("acceptance implementation changed")
    inventories = [json.loads((tree/"inventory/hosts.json").read_text())[host] for tree in (old, new)]
    for key in ("system", "username", "ci", "useComin", "desktop", "criticalServices", "localName"):
        if inventories[0].get(key) != inventories[1].get(key):
            raise ValueError(f"{host} health inputs changed")
    print(host, "only acceptance inventory and 5 system assembly derivations differ")


def check():
    report = verify.evaluate()
    baseline = json.loads((verify.ROOT/"migration/baseline.json").read_text())
    inventory = json.loads((verify.ROOT/"inventory/hosts.json").read_text())
    ref = "git+" + Path(os.environ["SOURCE"]).resolve(strict=True).as_uri() + "?rev=" + report["commit"] + "&allRefs=1"
    def systems(source):
        expr = "checks: builtins.intersectAttrs (builtins.fromJSON " + json.dumps(json.dumps(dict.fromkeys(report["names"]))) + ") checks"
        return json.loads(verify.run("nix", "eval", "--offline", "--no-write-lock-file", "--no-update-lock-file",
                                     "--option", "allow-import-from-derivation", "false", "--json",
                                     source+"#lib.hostChecks", "--apply", expr, timeout=540))
    old, new = systems(ref), systems(".")
    for name in report["names"]:
        validate(name, inventory[name], old[name], new[name], baseline["hosts"][name])


if __name__ == "__main__":
    check()
