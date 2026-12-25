"""Preview an evaluated local system, or explicitly try it with a fallback."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import doctor
import maintenance
import vps_plan


WORKER = Path(__file__).with_name("rollout-worker.sh")
UNIT = "nixos-health-rollout"
RESULTS = {0: "trial_healthy", 20: "precondition_changed", 21: "restored",
           22: "restore_failed", 23: "state_changed"}


def candidate(host):
    evaluated = maintenance.evaluate(host)
    result = maintenance.run(["nix-store", "--query", "--outputs", evaluated["drv"]])
    return result.stdout.decode().strip()


def usable(path, hostname):
    pattern = r"/nix/store/[0-9a-z]{32}-nixos-system-" + re.escape(hostname) + r"-[0-9][a-zA-Z0-9.+_-]*"
    executable = Path(path) / "bin/switch-to-configuration"
    return bool(re.fullmatch(pattern, path) and str(Path(path).resolve()) == path
                and executable.is_file() and os.access(executable, os.X_OK))


def health(snapshot):
    rows = snapshot["checks"]
    system = rows.get("NixOS", {})
    unhealthy = [unit for unit in snapshot["requiredUnits"]
                 if unit in snapshot["unavailable"] or rows.get(unit, {}).get("restarts") != 0]
    return {"current": system.get("currentPath"), "default": system.get("defaultPath"),
            "unhealthyUnits": unhealthy, "warnings": snapshot["warnings"],
            "timestamp": snapshot["timestamp"]}


def plan(host):
    spec = doctor.local_spec(host)
    hostname = spec.get("localName", host)
    target = candidate(host)
    snapshot = doctor.snapshot(host)
    before = health(snapshot)
    old = before["current"]
    blockers = []
    if spec["useComin"]:
        blockers.append("managed_by_comin")
    if not usable(target, hostname):
        blockers.append("target_invalid" if Path(target).exists() else "target_not_built")
    if not old or not usable(old, hostname) or old != before["default"]:
        blockers.append("no_stable_default")
    if before["unhealthyUnits"]:
        blockers.append("unhealthy_baseline")
    if any(row.get("critical") for row in snapshot["checks"].values()):
        blockers.append("low_disk_space")
    if target == old:
        blockers.append("already_running")
    return {"host": host, "hostname": hostname, "target": target, "restore": old,
            "requiredUnits": snapshot["requiredUnits"], "before": before,
            "status": "blocked" if blockers else "ready", "blockers": blockers,
            "activation": "not_run", "permanentSwitch": "not_run"}


def start(report):
    # No root shell reads from a mutable checkout. Use the pinned previous
    # system's tools, and keep the transaction alive if the client disconnects.
    old = report["restore"]
    command = [
        "/run/wrappers/bin/sudo", "-n", "--", old + "/sw/bin/systemd-run",
        "--unit=" + UNIT, "--quiet", "--wait", "--collect", "--service-type=exec",
        "--expand-environment=no", "--", old + "/sw/bin/bash", "--noprofile", "--norc",
        "-c", WORKER.read_text(), UNIT, report["hostname"], old, report["target"],
        *report["requiredUnits"],
    ]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                timeout=1200)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        return "check_worker"
    return RESULTS.get(result.returncode, "check_worker")


def trial(host, target, restore):
    doctor.local_spec(host)
    if not target or not restore:
        raise ValueError("Specify both reviewed system paths")
    # Run without root. Only the already-built and re-evaluated output may run.
    maintenance.lint(vps_plan.SYSTEMS)
    maintenance.unit()
    report = plan(host)
    if (target, restore) != (report["target"], report["restore"]):
        report["blockers"].append("reviewed_paths_changed")
        report["status"] = "blocked"
    if report["blockers"]:
        return report
    result = start(report)
    report.update(activation=result, status="failed")
    after = health(doctor.snapshot(host))
    report["after"] = after
    report["newWarnings"] = sorted(set(after["warnings"]) - set(report["before"]["warnings"]) - {"NixOS"})
    expected = target if result == "trial_healthy" else restore
    if result in ("trial_healthy", "restored"):
        if after["current"] != expected or after["default"] != restore or after["unhealthyUnits"]:
            report["status"] = "postcheck_failed"
        else:
            report["status"] = result
    return report


def main(action, host, fmt):
    try:
        if fmt not in ("text", "json"):
            raise ValueError("Expected FORMAT=text or FORMAT=json")
        if action == "rollout-plan":
            report = plan(host)
        elif action == "rollout-test":
            report = trial(host, os.getenv("ROLLOUT_TARGET"), os.getenv("ROLLOUT_RESTORE"))
        else:
            raise ValueError("Unknown rollout action")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        report = {"host": host, "status": "error", "error": type(exc).__name__}
    print(json.dumps(report, ensure_ascii=False, indent=2 if fmt == "text" else None))
    return int(report["status"] not in ("ready", "trial_healthy"))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2], os.getenv("DOCTOR_FORMAT", "text")))
