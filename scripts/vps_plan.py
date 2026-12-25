"""Select VPS cache builds and deployment branches using local Git refs only."""

import json
import re
import subprocess
import sys

import inventory


SYSTEMS = inventory.load()
DEPLOY = tuple(name for name, h in SYSTEMS.items() if h["ci"] == "publish")
HOSTS = tuple(name for name, h in SYSTEMS.items() if h["ci"] in ("cache", "publish"))
# These files are part of the Comin systemd service closure.
COMIN_FILES = {"system/comin-acceptance.nix", "scripts/doctor.py", "scripts/comin_accept.py"}
# Explicit exclusions only. Shared inputs, workflows and unfamiliar paths build all.
LOCAL_DIRS = (
    "docs/", "skills/", "hosts/desktop/", "hosts/laptop/", "checks/",
    "config/emacs/", "config/honk/", "config/themes/", "config/wallpapers/", "config/wlogout/",
)
# Only the offline test derivation copies these tools. Keep them separate
# from LOCAL_FILES, which maintenance.affected also uses for desktop inputs.
MAINTENANCE_FILES = {
    "scripts/evolution.py", "scripts/evolution_signals.py", "scripts/issue_comments.py",
    "scripts/issue_queue.py", "scripts/issue_worker.py", "scripts/maintenance_gate.py",
}
LOCAL_FILES = {
    "AGENTS.md", "Readme.org", "agents.org", "scripts/ci_checks.py",
    "scripts/delivery.py", ".github/pull_request_template.md", "scripts/rollout.py", "scripts/rollout-worker.sh",
    "config/chromium.nix", "config/clipboard-history.nix", "config/desktop-home.nix",
    "config/fcitx.nix", "config/firefox.nix", "config/gnupg.nix", "config/hermes.nix",
    "config/hyprland.nix", "config/misc.nix", "config/mpv.nix", "config/password-store.nix",
    "config/rofi.nix", "config/session-service.nix", "config/swaync.nix",
    "config/v2rayn-autostart.nix", "config/voxtype.nix", "config/waybar.nix", "config/wlogout.nix",
    "system/desktop-base.nix", "system/desktop-packages.nix", "packages/honk-core.nix",
    "scripts/honk_dns.py", "scripts/honk_rules.py", "scripts/tailscale_exit_failover.py",
    "scripts/list-hypr-bindings.nix", "scripts/laptop-media.sh",
}


def affects(path, host):
    if path.startswith("profiles/server/"):
        return SYSTEMS[host]["useHomeManager"]
    if path in COMIN_FILES:
        return SYSTEMS[host]["useComin"]
    if path in MAINTENANCE_FILES or path in LOCAL_FILES or path.startswith(LOCAL_DIRS):
        return False
    if path.startswith("scripts/test_") and path.endswith(".py"):
        return False
    for owner in HOSTS:
        if path == f"hosts/{owner}/README.md":
            return False
        if path.startswith(f"hosts/{owner}/"):
            return owner == host
    return True


def changes(base):
    result = subprocess.run(
        ["git", "diff", "--no-renames", "--no-ext-diff", "--name-only", "-z", base, "HEAD", "--"],
        capture_output=True, timeout=30,
    )
    if result.returncode:
        return None
    return result.stdout.decode(errors="surrogateescape").split("\0")[:-1]


def select(before):
    # Manual runs, a new branch or missing history require a full build.
    if not re.fullmatch("[0-9a-f]{40}", before) or before == "0" * 40:
        return list(HOSTS)
    selected = []
    for host in HOSTS:
        # A superseded run may have skipped promotion. Check each deployed
        # branch independently, including older outstanding changes.
        base = before if host not in DEPLOY else f"refs/remotes/origin/deploy/{host}"
        paths = changes(base)
        if paths is None:
            return list(HOSTS)
        if any(affects(path, host) for path in paths):
            selected.append(host)
    return selected


if __name__ == "__main__":
    hosts = select(sys.argv[1])
    print("hosts=" + json.dumps(hosts))
    print("deploy=" + " ".join(host for host in hosts if host in DEPLOY))
