"""Read-only maintenance commands. No build, activation, SSH or lock updates."""
import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import inventory
import vps_plan


ROOT = inventory.ROOT
NIX_FLAGS = ["--no-update-lock-file", "--option", "allow-import-from-derivation", "false"]


def run(args, *, timeout=60, env=None, quiet=False):
    result = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=timeout,
                            env={**os.environ, "LC_ALL": "C", **(env or {})})
    if result.returncode:
        if not quiet:
            sys.stderr.buffer.write(result.stderr)
        raise RuntimeError(f"{args[0]} exited with status {result.returncode}")
    return result


def git_paths(*args):
    data = run(["git", *args, "-z", "--"]).stdout
    return [os.fsdecode(p) for p in data.split(b"\0") if p]


def inspect_hosts(hosts):
    fields = ("username", "system", "desktop", "useHomeManager", "useStylix",
              "useAgenix", "ci", "useComin", "criticalServices")
    return {name: {k: host[k] for k in fields} for name, host in hosts.items()}


def affected(path, hosts):
    if path.startswith(("docs/", "skills/", "scripts/test_")) or path in {"README.org","AGENTS.md"}:
        return set()
    if path.startswith("hosts/"):
        name = path.split("/")[1]
        if name in hosts:
            return {name}
    if path.startswith("profiles/server/"):
        return {name for name, h in hosts.items() if h["useHomeManager"]}
    if path.startswith("system/relay-monitor/"):
        return set(hosts) & {"104-vps", "racknerd-vps"}
    if path.startswith(("config/emacs/", "config/honk/", "config/themes/", "config/wallpapers/", "config/wlogout/")):
        return {"desktop"} if "desktop" in hosts else set(hosts)
    if path in vps_plan.COMIN_FILES:
        return {name for name, h in hosts.items() if h["useComin"]}
    return set(hosts)


def impact(hosts):
    paths = set(git_paths("diff", "--no-renames", "--no-ext-diff", "--name-only", "HEAD"))
    paths.update(git_paths("ls-files", "--others", "--exclude-standard"))
    return describe_changes(paths, hosts)


def describe_changes(paths, hosts):
    changes = {p: sorted(affected(p, hosts)) for p in sorted(paths)}
    selected = {name for names in changes.values() for name in names}
    return {"changes": changes, "affected": sorted(selected),
            "unaffected": sorted(set(hosts) - selected),
            "checks": ["lint", "unit"] + ["verify HOST=" + h for h in sorted(selected)]}


def lint(hosts):
    if inventory.makefile(hosts) != (inventory.DIRECTORY / "hosts.mk").read_text():
        raise ValueError("Stale inventory/hosts.mk. Regenerate with scripts/inventory.py")
    actual = {p.parent.name for p in (ROOT / "hosts").glob("*/configuration.nix")}
    if set(hosts) != actual:
        raise ValueError("Inventory differs from hosts/*/configuration.nix")
    counts = {"nix": 0, "python": 0, "shell": 0}
    for name in git_paths("ls-files", "--cached", "--others", "--exclude-standard"):
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix == ".nix":
            run(["nix-instantiate", "--parse", "--", name])
            counts["nix"] += 1
        elif path.suffix == ".py":
            ast.parse(path.read_bytes(), filename=name)
            counts["python"] += 1
        elif path.suffix == ".sh":
            run(["bash", "-n", "--", name])
            counts["shell"] += 1
    return counts


def unit():
    with tempfile.TemporaryDirectory() as home:
        result = run([sys.executable, "-I", "-B", "-m", "unittest", "discover",
                      "-s", "scripts", "-p", "test_*.py"], env={"HOME": home}, timeout=180)
    count = re.search(rb"Ran (\d+) tests?", result.stderr)
    if not count or not int(count[1]):
        raise ValueError("No tests discovered")
    return int(count[1])


def evaluate(host):
    result = run(["nix", "eval", "--offline", *NIX_FLAGS, "--json",
                  ".#lib.hostChecks." + host], timeout=300)
    return json.loads(result.stdout)


# Match package names at a version boundary, not unit names or wrappers.
HEAVY_SOURCE = re.compile(
    r"(?:chromium(?:-unwrapped)?|llvm|clang|cuda(?:-toolkit)?|emacs(?:-nox|-pgtk|-gtk3)?|"
    r"firefox(?:-unwrapped)?|webkit(?:gtk)?|gcc|rustc|qtwebengine|linux|electron|libreoffice|"
    r"thunderbird(?:-unwrapped)?|mesa|qtbase|nodejs|ghc|zig)(?:-(?:unstable-)?[0-9][\w.+-]*)?$", re.I)


def heavy_source(name):
    return bool(HEAVY_SOURCE.fullmatch(name) and not name.endswith(("-modules-shrunk", "-modules", "-headers")))


class CacheUnavailable(ValueError):
    """A cache warning makes even a successful Nix exit inconclusive."""


def parse_plan(output):
    """Validate Nix's human-readable dry-run counts before reporting costs."""
    builds = []
    fetches = []
    expected = [0, 0]
    download = None
    for line in output.splitlines():
        match = re.fullmatch(r"(?:this|these (\d+)) (derivations?|paths?) will be (built|fetched)(.*):", line)
        if match:
            fetching = match[3] == "fetched"
            expected[fetching] += int(match[1] or 1)
            if fetching:
                size = re.search(r"\(([^,()]+) download", match[4])
                download = size[1] if size else "unknown"
        elif line.startswith("  /nix/store/"):
            name = Path(line.strip()).name
            (builds if name.endswith(".drv") else fetches).append(name)
        elif re.search(r"unable to download|error:|ignoring (?:untrusted )?substituter|disabling substituter|cannot connect", line, re.I):
            raise CacheUnavailable("Cache query failed")
        elif "will be" in line or "would be" in line:
            raise ValueError("Unrecognized Nix plan format")
    if expected != [len(builds), len(fetches)]:
        raise ValueError("Incomplete Nix plan, cannot estimate build cost")
    if len(set(builds)) != len(builds) or len(set(fetches)) != len(fetches):
        raise ValueError("Duplicate Nix plan entry")
    return {"buildCount": len(builds), "fetchCount": len(fetches),
            "download": download or "0 B", "heavyCandidates": [
                d for d in builds if heavy_source(d.partition("-")[2].removesuffix(".drv"))],
            "derivations": builds, "fetchPaths": fetches}


def cost(host, cache, *, quiet=False, drv=None):
    flags = [] if cache else ["--offline"]
    plan = run(["nix", "build", "--dry-run", "--no-link", *NIX_FLAGS, *flags,
                "--option", "print-missing", "true", "--log-format", "raw",
                drv + "^*" if drv else f".#nixosConfigurations.{host}.config.system.build.toplevel"],
               timeout=300, quiet=quiet)
    return {"host": host, "mode": "cache" if cache else "offline",
            **parse_plan(plan.stderr.decode(errors="replace"))}


def display(report):
    if report["command"] == "inspect" and "hosts" in report:
        print("Host | User | Desktop | HM | Stylix | agenix | CI | Activation")
        for name, h in report["hosts"].items():
            flags = ["yes" if h[k] else "no" for k in ("useHomeManager", "useStylix", "useAgenix")]
            print(" | ".join([name, h["username"], h["desktop"] or "-", *flags, h["ci"],
                              "Comin" if h["useComin"] else "manual"]))
        return
    for key, value in report.items():
        if key == "changes":
            for path, names in value.items():
                print(f"{path} -> {', '.join(names) or '-'}")
            continue
        if isinstance(value, list):
            value = ", ".join(value[:12]) + (" … (FORMAT=json)" if len(value) > 12 else "")
        print(f"{key}  {value if value != '' else '-'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect", "impact", "cost", "verify", "lint", "unit"))
    parser.add_argument("host", nargs="?")
    args = parser.parse_args()
    cmd = args.command
    report = {"command": cmd, "status": "passed"}
    fmt = os.getenv("MAINT_FORMAT", "text")
    try:
        hosts = vps_plan.SYSTEMS
        if fmt not in ("text", "json"):
            raise ValueError("Expected FORMAT=text or FORMAT=json")
        if cmd in ("cost", "verify") and args.host not in hosts:
            raise ValueError("Select a host from the inventory")
        if cmd == "inspect":
            report["hosts"] = inspect_hosts(hosts)
        elif cmd == "impact":
            report.update(impact(hosts))
        elif cmd == "cost":
            cache = os.getenv("MAINT_CACHE", "0")
            if cache not in ("0", "1"):
                raise ValueError("Use CACHE=0 or CACHE=1")
            report.update(cost(args.host, cache == "1"))
        else:
            if cmd == "verify":
                report.update(host=args.host, lint="not_run", unit="not_run", evaluation="not_run",
                              integration="not_run", build="not_run", activation="not_run")
            stages = {"lint": lambda: lint(hosts), "unit": unit,
                      "evaluation": lambda: evaluate(args.host)}
            for stage, check in stages.items():
                if cmd in (stage, "verify"):
                    report[stage] = "failed"
                    value = check()
                    if stage == "evaluation":
                        report["hostChecks"] = value["checks"]
                        value = value["drv"]
                    report[stage + "Result"] = value
                    report[stage] = "passed"
    except (OSError, RuntimeError, ValueError, SyntaxError, subprocess.TimeoutExpired) as exc:
        report.update(status="failed", error=str(exc))
    if fmt == "json":
        print(json.dumps(report, ensure_ascii=True))
    else:
        display(report)
    return int(report["status"] == "failed")


if __name__ == "__main__":
    sys.exit(main())
