"""Read-only local NixOS health report. Never start a service or probe a peer."""

from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import inventory


_records = ContextVar("diagnostics", default=None)


def run(*args, timeout=4):
    """Do not print raw logs, daemon errors, network addresses or user details."""
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, errors="replace",
                                timeout=timeout, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def read(path):
    try:
        if path.is_file():
            with path.open() as stream:
                return stream.read(262144).strip()
    except (OSError, UnicodeError):
        pass
    return ""


def props(text):
    return dict(line.split("=", 1) for line in (text or "").splitlines() if "=" in line)


def report(label, message, ok=True, *, key=None, **metrics):
    level = "INFO" if ok is None else "OK" if ok else "WARN"
    records = _records.get()
    if records is None:
        print(f"[{level:4}] {label:<21} {message}")
    else:
        records[key or label] = {"level": level, "message": message, **metrics}


def local_spec(host):
    spec = inventory.load().get(host)
    if not spec or spec.get("localName", host) != os.uname().nodename:
        raise ValueError("仅支持清单中的本机")
    return spec


def required_units(spec):
    units = ["sshd", "firewall", *spec["criticalServices"]]
    if spec["useComin"]:
        units.append("comin")
    return list(dict.fromkeys(units))


def system_path(link):
    try:
        target = link.resolve(strict=True)
        return target if target.is_dir() else None
    except (OSError, RuntimeError):
        return None


def generations(profiles=Path("/nix/var/nix/profiles"), runtime=Path("/run"), *, use_comin=False):
    current = system_path(runtime / "current-system")
    booted = system_path(runtime / "booted-system")
    system = profiles / "system"
    comin = profiles / "system-profiles" / "comin"
    # A Comin switch advances its own profile. The system profile can stay
    # at the original bootstrap generation even after successful switches.
    source = comin if use_comin else system
    system_target = system_path(system)
    default = system_path(comin) if use_comin else system_target

    def label(profile, link):
        match = re.fullmatch(rf"{profile.name}-(\d+)-link", link.name)
        if match:
            return f"comin-{match[1]}" if profile == comin else match[1]

    names = {}
    for profile in ([comin, system] if use_comin else [system]):
        for link in profile.parent.glob(f"{profile.name}-*-link"):
            generation = label(profile, link)
            target = system_path(link)
            if generation and target:
                names.setdefault(target, []).append(generation)

    def name(target, profile=None):
        if not target:
            return None
        if profile and profile.is_symlink():
            try:
                primary = label(profile, profile.readlink())
            except OSError:
                primary = None
            if primary:
                return primary
        return "/".join(sorted(names.get(target, []))) or target.name[:8]

    primary = name(default, source)
    running = primary if current == default else name(current)
    initial = running if booted == current else name(booted)
    traditional = name(system_target, system)
    matches = current == default if current and default else None
    note = f"本次开机 {initial or '未知'} · 当前运行 {running or '未知'}"
    if use_comin:
        note += f" · Comin 管理代 {primary or '不可用'} · 传统系统代 {traditional or '不可用'}"
    else:
        note += f" · 默认 {primary or '不可用'}"
    report("NixOS", note, bool(booted and matches), booted=initial, current=running,
           default=primary, defaultSource=source.name, matchesDefault=matches,
           currentPath=str(current) if current else None, defaultPath=str(default) if default else None,
           bootedPath=str(booted) if booted else None, system=traditional,
           systemPath=str(system_target) if system_target else None)
    if not booted or not default:
        return current
    changes = [item for item in ("kernel", "initrd", "kernel-modules")
               if (booted / item).resolve() != (default / item).resolve()]
    report("Kernel", os.uname().release + (" · 下次启动变化 " + ", ".join(changes) if changes else ""),
           None if changes else True)
    return current


def workspace():
    changes = run("git", "--no-optional-locks", "status", "--porcelain", "-z", "--no-renames")
    if changes is not None:
        count = changes.count("\0")
        report("Git", f"{count} 个路径有未提交改动", None, pending=count)
    # Even offline Nix evaluation may try to fetch a missing private input.
    target = os.getenv("DOCTOR_SYSTEM")
    if target:
        if not re.fullmatch(r"/nix/store/[0-9a-z]{32}-nixos-system-[^/]+", target) or not Path(target).is_dir():
            report("Build", "请提供本机已构建的系统路径", False)
        elif Path(target) == Path("/run/current-system").resolve():
            report("Build", "指定构建与运行代一致")
        else:
            report("Build", "指定构建与运行代不同，尚未激活", None)


def disk(path, warning, critical):
    try:
        stats = os.statvfs(path)
    except OSError:
        report(path, "无法读取余量", False, critical=True)
        return
    free = stats.f_bavail * stats.f_frsize / 2**30
    note = " · 空间紧张" if free < critical else " · 余量偏低" if free < warning else ""
    report(path, f"普通用户可用 {free:.1f} GiB{note}", free >= warning,
           availableGiB=round(free, 2), critical=free < critical)


def clock():
    sync = Path("/run/systemd/timesync/synchronized").exists()
    adjtime = read(Path("/etc/adjtime")).splitlines()
    rtc = adjtime[2] if len(adjtime) == 3 and adjtime[2] in ("LOCAL", "UTC") else "未知"
    note = "本次开机已同步" if sync else "未发现 timesyncd 同步标记"
    report("NTP / RTC", f"{note} · RTC {rtc}", sync)
    jump = run("journalctl", "-q", "-b", "-u", "systemd-journald.service", "-n", "1",
               "--no-pager", "-o", "cat", "--grep=Time jumped backwards")
    if jump:
        report("Clock", "本次开机有时钟回拨记录", False)


def service(name, *, user=False, legacy=False):
    state = props(run("systemctl", *(["--user"] if user else []), "show",
                      "-p", "LoadState,ActiveState,NRestarts", name + ".service"))
    active = state.get("ActiveState")
    if active not in {"active", "inactive", "activating", "deactivating", "failed", "reloading", "maintenance"}:
        active = None
    restarts = state.get("NRestarts", "")
    count = int(restarts) if re.fullmatch("[0-9]{1,10}", restarts) else None
    if legacy and state.get("LoadState") == "not-found":
        report(name, "未发现旧用户服务")
    elif active is None:
        report(name, "无法读取服务状态", False, active=None, restarts=None)
    else:
        healthy = state.get("LoadState") == "loaded" and active == ("inactive" if legacy else "active") and count == 0
        report(name, f"{active} · 自动重启 {count if count is not None else '?'} 次", healthy,
               active=active, restarts=count, loaded=state.get("LoadState") == "loaded")


def nix_trust():
    # Inspect only the generated file. Never print user names or follow includes.
    config = read(Path("/etc/nix/nix.conf"))
    values = re.findall(r"(?m)^[ \t]*(?:extra-)?trusted-users[ \t]*=[ \t]*([^#\n]*)", config)
    if not values:
        report("Nix trust", "未确认本机 trusted-users 配置", None)
        return
    wheel = any("@wheel" in value.split() for value in values)
    report("Nix trust", "发现 @wheel 信任" if wheel else "主配置未列出 @wheel", not wheel,
           wheelTrusted=wheel)


def exit_node():
    try:
        status = json.loads(run("tailscale", "status", "--json", "--peers=false") or "{}")
        node = status.get("Self") or {}
        online = status.get("BackendState") == "Running" and node.get("Online") is True
        enabled = node.get("ExitNodeOption") is True
        warnings = len(status.get("Health") or [])
        if not node:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        report("Tailscale", "无法读取本机出口状态", False)
        return
    report("Tailscale", f"{'在线' if online else '离线'} · 出口{'已启用' if enabled else '未启用'}"
           f" · {warnings} 条健康告警", online and enabled and not warnings,
           online=online, exitNode=enabled, warnings=warnings)


def comin_target(host, current):
    # Read only the local daemon. A new commit can reuse an already deployed
    # store path, so comparing it to the last switch commit would be misleading.
    try:
        status = json.loads(run("comin", "status", "--json") or "{}")
        generation = status["builder"]["generation"]
        git = generation["source"]["git"]
        commit = git["selected_commit_id"]
        if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
            raise ValueError
        branch_ok = git["selected_branch_name"] == "deploy/" + host
        built = generation["eval_status"] == "evaluated" and generation["build_status"] == "built"
        matches = current is not None and generation["out_path"] == str(current)
        deployment = status["deployer"]["deployment"]
        deployed = deployment["status"] == "done"
        fetched = (status.get("fetcher") or {}).get("git_repository_status") or {}
        suspended = status["deployer"]["is_suspended"]
        if not isinstance(suspended, bool):
            raise ValueError
        latest = fetched.get("selected_commit_id") == commit
    except (ValueError, KeyError, TypeError, AttributeError):
        report("Comin target", "无法确认本机 Comin 目标", False)
        return
    state = (_records.get() or {}).get("NixOS", {})
    pending = False
    if host == "laptop":
        # A successful boot operation can be staged for days. Never mistake
        # a failed deployment, a stale target or a temporary test for staging.
        target = deployment.get("generation")
        deployed = (deployed and deployment.get("operation") == "boot"
                    and isinstance(target, dict) and target.get("out_path") == generation["out_path"])
        # A first persistent switch can start Comin before the next reboot.
        # In that window the traditional system profile anchors the live
        # generation. A temporary test matches neither stable path.
        booted = state.get("bootedPath")
        stable = bool(current and booted and state.get("currentPath") == str(current)
                      and str(current) in (booted, state.get("systemPath")))
        pending = bool(deployed and built and latest and branch_ok and not suspended
                       and not matches and stable
                       and state.get("defaultSource") == "comin" and state.get("defaultPath")
                       and state["defaultPath"] == generation["out_path"])
        if pending:
            state.update(level="INFO", pendingBoot=True)
    note = f"选中提交 {commit[:12]}"
    if not branch_ok:
        note += " · 分支不符"
    if suspended:
        note += " · 部署暂停"
    if not built:
        note += " · 求值或构建未完成"
    else:
        note += " · 与运行代一致" if matches else " · 与运行代不同"
    if not deployed:
        note += " · 部署未成功完成"
    if pending:
        note += " · 已准备下次启动，尚未验收新系统"
    report("Comin target", note, None if pending else branch_ok and not suspended and built and deployed and matches,
           pendingBoot=pending,
           selectedCommit=commit, matchesBranch=branch_ok, built=built, deploymentDone=deployed,
           matchesCurrent=matches, suspended=suspended, matchesFetched=latest)


def listener_sockets():
    text = run("ss", "-H", "-lntu")
    if text is None:
        return None
    return {(fields[0], fields[4]) for line in text.splitlines()
            if len(fields := line.split()) >= 5}


def comin_metrics():
    sockets = listener_sockets()
    if sockets is None:
        report("Comin metrics", "无法读取监听端口", False)
        return
    bindings = {addr for proto, addr in sockets if proto == "tcp" and addr.endswith(":4243")}
    local = "127.0.0.1:4243" in bindings
    extra = bool(bindings - {"127.0.0.1:4243", "[::1]:4243"})
    note = "回环端口已监听" if local else "缺少预期的回环监听"
    report("Comin metrics", note + (" · 存在非回环监听" if extra else ""), local and not extra,
           listening=local, otherBindings=extra)


def listeners():
    sockets = listener_sockets()
    if sockets is None:
        report("Listeners", "无法读取监听端口", False)
        return
    for label, ports in (("Honk DNS", (("tcp", 53), ("udp", 53))),
                         ("Doona", (("tcp", 9090),)),
                         ("104 VPS monitor", (("tcp", 9092),))):
        missing = [f"{proto}/{port}" for proto, port in ports
                   if (proto, f"127.0.0.1:{port}") not in sockets]
        extra = any(proto == transport and address.endswith(f":{port}")
                    and address.rsplit(":", 1)[0] not in {"127.0.0.1", "127.0.0.53", "127.0.0.54", "[::1]"}
                    for proto, address in sockets for transport, port in ports)
        note = "回环缺少 " + ", ".join(missing) if missing else "回环端口已监听"
        report(label, note + (" · 同端口有其他地址监听" if extra else ""), not missing and not extra,
               missing=missing, otherBindings=extra)

    # Inspect the generated alias only. Running ssh -G could run a Match exec hook.
    ssh = read(Path.home() / ".ssh/config")
    block = re.search(r"(?ims)^Host\s+racknerd-vps[ \t]*$(.*?)(?=^Host\s|^Match\s|\Z)", ssh)
    if (block and re.search(r"(?im)^\s*HostName\s+[0-9a-f:]*:[0-9a-f:]+\s*$", block[1])
            and not re.search(r"(?im)^\s*Proxy(?:Jump|Command)\s+", block[1])):
        report("RackNerd SSH", "已配置 IPv6 直连，未发起连接")
    elif block and re.search(r"(?im)^\s*ProxyJump\s+104-vps-oscar\s*$", block[1]):
        report("RackNerd SSH", "已配置 104 跳板，未发起连接")
    elif block and "127.0.0.1:20171" in block[1]:
        report("RackNerd SSH", "仍依赖本地 20171", ("tcp", "127.0.0.1:20171") in sockets)
    else:
        report("RackNerd SSH", "未识别 IPv6 直连或跳板配置", False)


def display():
    driver = read(Path("/sys/module/nvidia/version"))
    report("NVIDIA", driver or "无法读取驱动版本", bool(driver))
    try:
        monitors = json.loads(run("hyprctl", "-j", "monitors") or "[]")
        monitor = next(m for m in monitors if not m.get("disabled"))
        mode = f"{monitor['width']}×{monitor['height']} {monitor['refreshRate']:.1f} Hz"
        color = monitor.get("colorManagementPreset", "?")
        report("Hyprland", f"{mode} · {color} · {monitor.get('currentFormat', '?')}", None)
    except (ValueError, StopIteration, KeyError, TypeError, AttributeError):
        report("Hyprland", "没有可读取的图形会话", None)


def resume_history():
    # Limit the query to this boot and fixed messages. RTC corrections can make
    # wall-clock ranges misleading. Never print journal lines or process names.
    pattern = (r"^(Linux version |NVRM: Xid |PM: suspend (entry|exit)|"
               r"spd5118 .*PM: failed to resume|Failed to freeze unit 'user.slice'|"
               r"desktop-polkit-agent\.service: Main process exited, code=dumped|"
               r"\[drm:.*nvidia.*Flip event timeout)")
    events = run("journalctl", "-q", "-b", "--no-pager", "-o", "cat", "--grep", pattern,
                 "_TRANSPORT=kernel", "+", "_COMM=systemd-sleep", "+",
                 "USER_UNIT=desktop-polkit-agent.service")
    if not events:
        report("Boot log", "无法读取本次启动日志", None)
        return
    ok = True if events.startswith("Linux version ") else None
    if ok is None:
        report("Boot log", "本次启动日志不完整，仅统计可见记录", None)
    xids = re.findall(r"^NVRM: Xid .*?\): (\d+)\b", events, re.M)
    codes = "、".join(sorted(set(xids)))
    flips = events.count("Flip event timeout")
    report("GPU", f"本次开机 Xid {len(xids)} 次" + (f"（{codes}）" if codes else "")
           + f" · 显示翻转超时 {flips} 次", False if xids or flips else ok)
    entries = events.count("PM: suspend entry")
    exits = events.count("PM: suspend exit")
    freezes = events.count("Failed to freeze unit 'user.slice'")
    sensors = events.count("PM: failed to resume")
    if entries or exits or freezes or sensors:
        healthy = entries == exits and not (freezes or sensors)
        report("Suspend", f"进入 {entries} 次 · 返回 {exits} 次 · 用户进程冻结失败 {freezes} 次"
               f" · SPD5118 恢复错误 {sensors} 条", ok if healthy else False)
    else:
        report("Suspend", "本次开机未见挂起记录", None)
    crashes = events.count("desktop-polkit-agent.service: Main process exited, code=dumped")
    if crashes:
        report("PolicyKit", f"本次开机认证代理崩溃 {crashes} 次", False)


def data_mounts(home):
    """A writable underlying directory is not a successful bind mount."""
    device = run("findmnt", "-nro", "MAJ:MIN", "--mountpoint", "/data")
    motion = "projects/anime/martial-motion"
    bindings = {
        f"{motion}/generated": f"/{motion}/generated",
        f"{motion}/archive": f"/{motion}/archive",
        ".local/share/strata-qwen4/models": "/models/strata-qwen4/models",
        ".local/share/strata-qwen4/packs": "/models/strata-qwen4/packs",
    }
    if not device:
        report("Data", "/data 未挂载或无法核实，暂停依赖该盘的写入", False)
        return
    for target, source in bindings.items():
        value = run("findmnt", "-nro", "MAJ:MIN,FSROOT", "--mountpoint", str(home / target))
        ok = value == f"{device} {source}"
        report("Data", target + (" 已挂载" if ok else " 挂载缺失或来源不符"), ok, key="mount:" + target)


def editor():
    ghostel = run("emacs", "-Q", "--batch", "--eval",
                  '(princ (if (locate-library "ghostel") "yes" "no"))')
    report("Emacs", "Ghostel 可用" if ghostel == "yes" else "未确认 Ghostel 可用", ghostel == "yes")
    required = ("wrapfig.sty", "capt-of.sty", "ctexbook.cls", "xeCJK.sty", "fvextra.sty")
    missing = [file for file in required if not run("kpsewhich", file)]
    if not shutil.which("xelatex"):
        missing.append("xelatex")
    report("Org PDF", "未找到 " + ", ".join(missing) if missing else "XeLaTeX 与中文宏包可用",
           not missing)


def main(host):
    spec = local_spec(host)
    report("Host", f"{os.uname().nodename} → {host}")
    current = generations(use_comin=spec["useComin"])
    workspace()
    disk("/", 10, 5)
    if host in ("desktop", "laptop"):
        disk("/home", 25, 15)
        disk("/boot", 0.25, 0.1)
    clock()
    nix_trust()
    for name in required_units(spec):
        service(name)
    if spec["useComin"]:
        comin_target(host, current)
        comin_metrics()
    if host == "desktop":
        data_mounts(Path.home())
        service("hermes-agent", user=True)
        service("hermes-backend", user=True)
        service("104-vps-monitor-tunnel", user=True)
        service("mihomo", user=True, legacy=True)
        service("desktop-polkit-agent", user=True)
        exit_node()
        listeners()
        display()
        resume_history()
        editor()
    elif host == "laptop":
        service("jellyfin")
        service("samba-smbd")
    elif host in ("104-vps", "racknerd-vps"):
        service("relay-monitor" if host == "104-vps" else "racknerd-monitor")


def revisions():
    # The nixpkgs revision is not the configuration revision.
    head = run("git", "--no-optional-locks", "rev-parse", "--verify", "HEAD")
    try:
        current = json.loads(run("nixos-version", "--json") or "{}").get("configurationRevision")
    except (ValueError, AttributeError):
        current = None

    def valid(value):
        return value if isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value) else None

    head, current = valid(head), valid(current)
    return {"head": head, "running": current, "sameRevision": head == current if head and current else None}


def collect(check, *args):
    records = {}
    token = _records.set(records)
    try:
        check(*args)
    finally:
        _records.reset(token)
    return records


def snapshot(host):
    spec = local_spec(host)
    records = collect(main, host)
    required = required_units(spec)
    unavailable = [name for name in required
                   if records.get(name, {}).get("active") != "active" or not records[name].get("loaded")]
    warnings = [key for key, row in records.items() if row["level"] == "WARN"]
    return {"schema": 1, "host": host, "timestamp": int(time.time()), "revision": revisions(),
            "status": "warning" if warnings or unavailable else "ok", "warnings": warnings,
            "requiredUnits": required, "unavailable": unavailable, "checks": records}


def cli(host, fmt):
    try:
        if fmt == "json":
            print(json.dumps(snapshot(host), ensure_ascii=False))
        elif fmt == "text":
            main(host)
        else:
            raise ValueError("Expected FORMAT=text or FORMAT=json")
    except (ValueError, OSError) as error:
        if fmt == "json":
            print(json.dumps({"host": host, "status": "error", "error": type(error).__name__}))
        else:
            print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1], os.getenv("DOCTOR_FORMAT", "text")))
