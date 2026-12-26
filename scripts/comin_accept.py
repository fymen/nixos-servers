"""Local, read-only deployment acceptance. No SSH, Git fetch or rollback."""
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import doctor


EXTRA_UNITS = {
    "laptop": ("NetworkManager", "display-manager", "home-manager-oscar", "jellyfin", "samba-smbd"),
    "oracle-vps": ("cf-relay-tunnel", "home-manager-oscar"),
    "racknerd-vps": ("racknerd-monitor",),
    "104-vps": ("relay-monitor", "systemd-networkd", "systemd-resolved"),
}
MONITORS = {"racknerd-vps": 9091, "104-vps": 9092}


def ready(port, path):
    # Fixed loopback endpoint, without proxies or redirect following.
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            return False
        if path == "/metrics":
            return True
        data = json.loads(response.read(262144))
        return (data["ready"] is True and data["partial"] is False
                and 0 <= time.time() - data["ts"] <= 40)
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        connection.close()


def inspect(host, units):
    current = doctor.generations(use_comin=True)
    doctor.comin_target(host, current)
    doctor.comin_metrics()
    for unit in units:
        doctor.service(unit)
    doctor.report("metrics-http", "local HTTP", ready(4243, "/metrics"))
    if host in MONITORS:
        doctor.report("monitor", "recent complete sample", ready(MONITORS[host], "/api/status"))


def sample(host, units):
    rows = doctor.collect(inspect, host, units)
    target = rows.get("Comin target", {})
    pending = bool(host == "laptop" and target.get("pendingBoot") and rows.get("NixOS", {}).get("pendingBoot"))
    expected = {"NixOS": "INFO", "Comin target": "INFO"} if pending else {}
    failures = [key for key in ("NixOS", "Comin target", "Comin metrics", "metrics-http")
                if rows.get(key, {}).get("level") != expected.get(key, "OK")]
    if not target.get("matchesFetched"):
        failures.append("fetch")
    if host in MONITORS and rows.get("monitor", {}).get("level") != "OK":
        failures.append("monitor")
    # Comin can restart itself on a configuration change. Compare counts
    # across samples rather than failing forever on historical restarts.
    restarts = []
    for name in units:
        unit = rows.get(name, {})
        if not unit.get("loaded") or unit.get("active") != "active" or unit.get("restarts") is None:
            failures.append(name)
        restarts.append(unit.get("restarts"))
    identity = (target.get("selectedCommit"), rows.get("NixOS", {}).get("currentPath"), restarts, pending)
    return identity, failures


def accept(host, attempts=12):
    spec = doctor.local_spec(host)
    if not spec["useComin"] or host not in EXTRA_UNITS:
        raise ValueError("not a managed host")
    units = [*doctor.required_units(spec), *EXTRA_UNITS[host]]
    previous = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(8)
        identity, failures = sample(host, units)
        if not failures and identity == previous:
            result = "pending-boot" if identity[3] else "accepted"
            print(f"{result} host={host} commit={identity[0]} samples=2")
            return 0
        previous = None if failures else identity
    print(f"rejected host={host} checks={','.join(failures) or 'unstable'}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(accept(sys.argv[1]))
    except (ValueError, OSError, IndexError, RuntimeError):
        sys.exit("Deployment health unavailable")
