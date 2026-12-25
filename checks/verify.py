"""Offline migration checks. The optional comparison reads a pinned Git revision."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*cmd, timeout=30):
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=timeout)
    if result.returncode:
        raise ValueError(f"{cmd[0]} failed ({result.returncode})")
    return result.stdout.strip()


def evaluate():
    expr = """
    let
      outputs = (import ./flake.nix).outputs { self = {}; nixpkgs = {}; home-manager = {}; };
      report = outputs.lib.migration;
      hosts = builtins.fromJSON (builtins.readFile ./inventory/hosts.json);
      baseline = builtins.fromJSON (builtins.readFile ./migration/baseline.json);
      check = import ./checks/migration.nix;
      rejects = value: !(builtins.tryEval (check value)).success;
      invalid = name: let old = hosts.${name}; in
        rejects { inherit baseline; hosts = hosts // { ${name} = old // { useComin = !old.useComin; }; }; }
        && rejects { inherit baseline; hosts = builtins.removeAttrs hosts [ name ]; }
        && rejects { inherit hosts; baseline = baseline // { schema = 0; }; };
    in
    assert builtins.attrNames outputs.nixosConfigurations == report.names;
    assert report.mode == "offline" && !report.deploymentEnabled;
    assert builtins.all invalid report.names;
    report
    """
    return json.loads(run("nix-instantiate", "--eval", "--strict", "--json", "--expr", expr))


def compare(report, hosts, baseline):
    if not os.environ.get("SOURCE"):
        raise ValueError("set SOURCE to a local clone of the legacy repository")
    source = Path(os.environ["SOURCE"]).resolve(strict=True)
    revision = report["commit"]

    def git(*args):
        return run("git", "--no-optional-locks", "--no-replace-objects", "-C", str(source), *args)

    for field, filename in (("lockBlob", "flake.lock"), ("checksBlob", "checks/hosts.nix")):
        if git("rev-parse", revision + ":" + filename) != baseline["source"][field]:
            raise ValueError(f"reference mismatch for {filename}")
    inventory = json.loads(git("show", revision + ":inventory/hosts.json"))
    for name in report["names"]:
        if git("rev-parse", revision + ":hosts/" + name) != baseline["hosts"][name]["tree"]:
            raise ValueError(f"{name} host tree mismatch")
        for field, value in hosts[name].items():
            if field != "stateVersion" and inventory[name][field] != value:
                raise ValueError(f"{name} inventory mismatch for {field}")

    # Evaluate only these hosts. Hash paths inside Nix and never print the raw output.
    names = " ".join(map(json.dumps, report["names"]))
    expr = """
      rows: builtins.listToAttrs (map (name: {
        inherit name;
        value = { inherit (rows.${name}) checks;
          drvSha256 = builtins.hashString "sha256" rows.${name}.drv;
        };
      }) [ %s ])
    """ % names
    ref = "git+" + source.as_uri() + "?rev=" + revision + "&allRefs=1#lib.hostChecks"
    results = json.loads(run("nix", "eval", "--offline", "--no-update-lock-file",
                             "--no-write-lock-file", "--option", "allow-import-from-derivation", "false",
                             "--json", ref, "--apply", expr, timeout=420))
    for name in report["names"]:
        for field in ("checks", "drvSha256"):
            if results[name][field] != baseline["hosts"][name][field]:
                raise ValueError(f"{name} reference changed for {field}")
    print("Reproduced source configuration for", ", ".join(report["names"]))


def main(command):
    report = evaluate()
    hosts = json.loads((ROOT / "inventory/hosts.json").read_text())
    baseline = json.loads((ROOT / "migration/baseline.json").read_text())
    if command == "check":
        print("Offline inventory and rejection cases passed for", ", ".join(report["names"]))
    elif command == "report":
        print(json.dumps(report, indent=2))
    elif command == "compare":
        compare(report, hosts, baseline)
    else:
        raise ValueError("expected check, report or compare")


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) == 2 else "")
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"Verification stopped ({exc})") from None
