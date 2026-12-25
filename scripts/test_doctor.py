"""Exercise local reporting with fake status data and disposable directories."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import doctor


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.output = StringIO()
        self.enterContext(redirect_stdout(self.output))

    def test_json_covers_inventory_services_and_does_not_echo_failures(self):
        for host, spec in doctor.inventory.load().items():
            self.output.seek(0)
            self.output.truncate()
            local = spec.get("localName", host)
            with self.subTest(host=host), patch.object(doctor.os, "uname", return_value=SimpleNamespace(
                nodename=local, release="test"
            )), patch.object(doctor, "run", return_value=None), patch.object(doctor, "read", return_value=""), \
                    patch.object(doctor, "generations"), patch.object(doctor, "disk"), \
                    patch.object(doctor, "clock"), patch.object(doctor.shutil, "which", return_value=None):
                self.assertEqual(doctor.cli(host, "json"), 0)
                data = json.loads(self.output.getvalue())
                self.assertEqual(data["status"], "warning")
                required = set(spec["criticalServices"]) | {"sshd", "firewall"}
                if spec["useComin"]:
                    required.add("comin")
                self.assertEqual(set(data["unavailable"]), required)
                self.assertEqual("Comin metrics" in data["checks"], spec["useComin"])
                self.assertEqual("Comin target" in data["checks"], spec["useComin"])
                self.assertEqual(data["checks"]["sshd"]["active"], None)
                self.assertIsNone(data["revision"]["sameRevision"])

    def test_nix_trust_reports_only_the_policy_flag(self):
        config = "trusted-users = root # @wheel\nextra-trusted-users = private-user @wheel\n"
        with patch.object(doctor, "read", return_value=config):
            doctor.nix_trust()
        self.assertIn("[WARN] Nix trust", self.output.getvalue())
        self.assertNotIn("private-user", self.output.getvalue())
        with patch.object(doctor, "read", return_value="trusted-users = root # @wheel\nother = @wheel\n"):
            doctor.nix_trust()
        self.assertIn("主配置未列出", self.output.getvalue())

    def test_no_version_guess_from_nixpkgs_revision(self):
        head = "a" * 40
        for payload, expected in (({"configurationRevision": head}, True),
                                  ({"configurationRevision": "b" * 40}, False),
                                  ({"nixpkgsRevision": head}, None), ([], None)):
            with patch.object(doctor, "run", side_effect=[head, json.dumps(payload)]):
                self.assertIs(doctor.revisions()["sameRevision"], expected)

    def test_wrong_host_fails_before_reading_state(self):
        with patch.object(doctor.os, "uname", return_value=SimpleNamespace(nodename="desktop")), \
                patch.object(doctor, "run") as run:
            self.assertEqual(doctor.cli("laptop", "json"), 1)
        run.assert_not_called()
        self.assertEqual(json.loads(self.output.getvalue())["status"], "error")

    def test_listener_detects_additional_bindings_without_printing_addresses(self):
        sockets = "tcp LISTEN 0 0 127.0.0.1:9090 *:*\ntcp LISTEN 0 0 192.0.2.1:9090 *:*"
        with patch.object(doctor, "run", return_value=sockets), patch.object(doctor, "read", return_value=""):
            doctor.listeners()
        self.assertIn("[WARN] Doona", self.output.getvalue())
        self.assertNotIn("192.0.2.1", self.output.getvalue())

    def test_generation_comparison_includes_changed_initrd(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for n in ("11", "12"):
            system = root / n
            system.mkdir()
            (root / f"system-{n}-link").symlink_to(system)
            for item in ("kernel", "kernel-modules"):
                (system / item).symlink_to(root / item)
        (root / "system").symlink_to("system-12-link")
        (root / "current-system").symlink_to("12")
        (root / "booted-system").symlink_to("11")
        doctor.generations(root, root)
        self.assertIn("本次开机 11 · 当前运行 12 · 默认 12", self.output.getvalue())
        self.assertIn("下次启动变化 initrd", self.output.getvalue())

    def capture(self, function, *args, **kwargs):
        records = {}
        token = doctor._records.set(records)
        try:
            function(*args, **kwargs)
        finally:
            doctor._records.reset(token)
        return records

    def test_comin_profile_is_authoritative_only_for_managed_hosts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        managed = root / "system-profiles"
        managed.mkdir()
        for generation in ("old", "new"):
            (root / generation).mkdir()
            for item in ("kernel", "kernel-modules", "initrd"):
                (root / generation / item).symlink_to(root / (item + generation))
        (root / "system-16-link").symlink_to(root / "old")
        (root / "system").symlink_to("system-16-link")
        (managed / "comin-8-link").symlink_to(root / "new")
        (managed / "comin").symlink_to("comin-8-link")
        (root / "current-system").symlink_to("new")
        (root / "booted-system").symlink_to("old")
        results = self.capture(doctor.generations, root, root, use_comin=True)
        state = results["NixOS"]
        self.assertEqual(state["level"], "OK")
        self.assertTrue(state["matchesDefault"])
        self.assertEqual(state["defaultSource"], "comin")
        self.assertEqual(state["current"], "comin-8")
        self.assertEqual(state["defaultPath"], str(root / "new"))
        self.assertEqual(state["system"], "16")
        self.assertEqual(state["systemPath"], str(root / "old"))
        self.assertIn("initrd", results["Kernel"]["message"])
        manual = self.capture(doctor.generations, root, root)
        self.assertEqual(manual["NixOS"]["level"], "WARN")
        self.assertEqual(manual["NixOS"]["defaultSource"], "system")
        self.assertNotIn("initrd", manual["Kernel"]["message"])

        (root / "current-system").unlink()
        (root / "current-system").symlink_to("old")
        drift = self.capture(doctor.generations, root, root, use_comin=True)["NixOS"]
        self.assertFalse(drift["matchesDefault"])
        self.assertEqual(drift["level"], "WARN")

    def test_missing_and_broken_comin_profile_do_not_fall_back_to_system(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "system-profiles").mkdir()
        (root / "old").mkdir()
        for alias in ("current-system", "booted-system", "system"):
            (root / alias).symlink_to("old")
        for broken in (False, True):
            if broken:
                (root / "system-profiles/comin").symlink_to("comin-9-link")
            rows = self.capture(doctor.generations, root, root, use_comin=True)
            self.assertEqual(rows["NixOS"]["level"], "WARN")
            self.assertIsNone(rows["NixOS"]["defaultPath"])
            self.assertIsNone(rows["NixOS"]["matchesDefault"])
            self.assertEqual(rows["NixOS"]["currentPath"], str(root / "old"))
            self.assertNotIn("Kernel", rows)

    def test_comin_target_accepts_new_commit_reusing_the_running_output(self):
        current = Path("/nix/store/test-system")
        git = {"selected_commit_id": "a" * 40, "selected_branch_name": "deploy/104-vps"}
        generation = {"source": {"git": git}, "eval_status": "evaluated",
                      "build_status": "built", "out_path": str(current)}
        deployer = {"is_suspended": False, "deployment": {"status": "done", "generation": {
            "source": {"git": {"selected_commit_id": "b" * 40}}}}}
        state = {"builder": {"generation": generation}, "deployer": deployer}
        for obj, updates, expected in (
            (git, {}, "OK"), (git, {"selected_branch_name": "private"}, "WARN"),
            (generation, {"out_path": "private"}, "WARN"), (deployer, {"is_suspended": True}, "WARN"),
            (generation, {"build_status": "failed", "build_err": "private"}, "WARN"),
            (deployer["deployment"], {"status": "failed", "error_msg": "private"}, "WARN"),
            (git, {"selected_commit_id": "private"}, "WARN"),
        ):
            with self.subTest(updates=updates), patch.dict(obj, updates), \
                    patch.object(doctor, "run", return_value=json.dumps(state)) as query:
                row = self.capture(doctor.comin_target, "104-vps", current)["Comin target"]
                query.assert_called_once_with("comin", "status", "--json")
                self.assertEqual(row["level"], expected)
                self.assertNotIn("private", json.dumps(row))
        for data in (None, "private", "null", '{"builder":null}'):
            with patch.object(doctor, "run", return_value=data):
                row = self.capture(doctor.comin_target, "104-vps", current)["Comin target"]
                self.assertEqual(row["level"], "WARN")

    def test_comin_metrics_requires_local_listener_without_exposed_sockets(self):
        local = "tcp LISTEN 0 0 127.0.0.1:4243 *:*"
        for extra in ("0.0.0.0", "*", "[::]", "192.0.2.1", "[2001:db8::1]"):
            data = local + f"\ntcp LISTEN 0 0 {extra}:4243 *:*"
            with self.subTest(address=extra), patch.object(doctor, "run", return_value=data):
                row = self.capture(doctor.comin_metrics)["Comin metrics"]
                self.assertTrue(row["otherBindings"])
                self.assertEqual(row["level"], "WARN")
                self.assertNotIn(extra + ":4243", json.dumps(row))
        for data, expected in ((local, "OK"), ("", "WARN"), (None, "WARN"),
                               (local.replace("tcp", "udp"), "WARN")):
            with patch.object(doctor, "run", return_value=data):
                self.assertEqual(self.capture(doctor.comin_metrics)["Comin metrics"]["level"], expected)

    def test_available_disk_excludes_reserved_blocks(self):
        stats = SimpleNamespace(f_bavail=14, f_bfree=35, f_frsize=2**30)
        with patch.object(doctor.os, "statvfs", return_value=stats):
            doctor.disk("/home", 25, 15)
        self.assertIn("[WARN]", self.output.getvalue())
        self.assertIn("14.0 GiB", self.output.getvalue())

    def test_service_restart_even_while_active(self):
        data = "ActiveState=active\nNRestarts=13\nLoadState=loaded"
        with patch.object(doctor, "run", return_value=data):
            doctor.service("tunnel", user=True)
        self.assertIn("[WARN]", self.output.getvalue())
        self.assertIn("13", self.output.getvalue())

    def test_missing_tcp_dns_and_wrong_address_are_not_healthy(self):
        data = ("udp UNCONN 0 0 127.0.0.1:53 *:*\n"
                "tcp LISTEN 0 0 0.0.0.0:53 *:*\n"
                "tcp LISTEN 0 0 127.0.0.1:9090 *:*")
        with patch.object(doctor, "run", return_value=data), patch.object(
            doctor, "read", return_value="Host racknerd-vps\n  proxyJump 104-vps-oscar\n"):
            doctor.listeners()
        self.assertIn("[WARN] Honk DNS", self.output.getvalue())
        self.assertIn("tcp/53", self.output.getvalue())
        self.assertNotIn("[WARN] Doona", self.output.getvalue())
        self.assertNotIn("[WARN] RackNerd", self.output.getvalue())

    def test_racknerd_direct_with_separate_jump_alias(self):
        ssh = ("Host racknerd-vps\n  HostName 2607:9d00:2000:307::45ce:7c0c\n"
               "Host racknerd-vps-via-104\n  ProxyJump 104-vps-oscar\n")
        with patch.object(doctor, "run", return_value=""), patch.object(doctor, "read", return_value=ssh):
            doctor.listeners()
        self.assertIn("IPv6 直连", self.output.getvalue())

    def test_exit_status_and_bad_responses_do_not_expose_details(self):
        for data in (None, "invalid", "[]", '{"BackendState":"Running","Self":{"Online":true,'
                     '"ExitNodeOption":true,"HostName":"private"},"Health":["private"]}'):
            with patch.object(doctor, "run", return_value=data) as run:
                doctor.exit_node()
                run.assert_called_once_with("tailscale", "status", "--json", "--peers=false")
        self.assertEqual(self.output.getvalue().count("[WARN]"), 4)
        self.assertNotIn("private", self.output.getvalue())

    def test_workspace_check_does_not_evaluate_or_connect(self):
        with patch.dict(doctor.os.environ, {}, clear=True), patch.object(
            doctor, "run", return_value=" M file\0") as run:
            doctor.workspace()
            self.assertEqual([c.args[0] for c in run.call_args_list], ["git"])
            self.assertIn("--no-optional-locks", run.call_args.args)
            self.assertIn("1 个路径", self.output.getvalue())

    def test_timeout_is_reported_as_unknown(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("systemctl", 4)):
            doctor.service("honk-core")
        self.assertIn("[WARN]", self.output.getvalue())
        self.assertNotIn("inactive", self.output.getvalue())

    def test_resume_counts_errors_separately_from_cycles(self):
        data = """Linux version 6.18
NVRM: Xid (PCI:0000:01:00): 31, pid=123, name=private
Failed to freeze unit 'user.slice': Connection timed out
PM: suspend entry (deep)
spd5118 0-0050: PM: failed to resume async: error -6
spd5118 0-0052: PM: failed to resume async: error -6
PM: suspend exit
desktop-polkit-agent.service: Main process exited, code=dumped, status=6/ABRT"""
        with patch.object(doctor, "run", return_value=data) as run:
            doctor.resume_history()
            self.assertIn("-b", run.call_args.args)
        result = self.output.getvalue()
        self.assertIn("Xid 1 次（31）", result)
        self.assertIn("进入 1 次 · 返回 1 次", result)
        self.assertIn("冻结失败 1 次", result)
        self.assertIn("恢复错误 2 条", result)
        self.assertIn("认证代理崩溃 1 次", result)
        self.assertNotIn("private", result)

    def test_missing_logs_and_incomplete_suspend_are_distinct(self):
        with patch.object(doctor, "run", side_effect=[None, "PM: suspend entry (deep)"]):
            doctor.resume_history()
            self.assertNotIn("Xid", self.output.getvalue())
            doctor.resume_history()
        self.assertIn("日志不完整", self.output.getvalue())
        self.assertIn("[WARN] Suspend", self.output.getvalue())

    def test_no_suspend_does_not_imply_resume_was_tested(self):
        with patch.object(doctor, "run", return_value="Linux version 6.18"):
            doctor.resume_history()
        self.assertIn("[INFO] Suspend", self.output.getvalue())
        self.assertIn("未见挂起记录", self.output.getvalue())

    def test_mounts_require_exact_subdirectory_on_the_data_device(self):
        with patch.object(doctor, "run", side_effect=[
            "8:2", "8:2 /projects/anime/martial-motion/generated", None,
            "8:3 /models/strata-qwen4/models", "8:2 /models/strata-qwen4/wrong",
        ]):
            doctor.data_mounts(Path("/home/test"))
        self.assertEqual(self.output.getvalue().count("[WARN]"), 3)
        with patch.object(doctor, "run", return_value=None) as query:
            doctor.data_mounts(Path("/home/test"))
        self.assertEqual(query.call_count, 1)
        self.assertIn("/data", self.output.getvalue())

    def test_out_of_project_desktop_is_not_probed(self):
        self.enterContext(patch.object(doctor.os, "uname", return_value=SimpleNamespace(nodename="desktop")))
        with self.assertRaises(ValueError), patch.object(doctor, "service") as service:
            doctor.main("desktop")
        service.assert_not_called()
