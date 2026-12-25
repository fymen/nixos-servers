"""Offline trial checks. Never run sudo, systemd or an actual activation."""
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import rollout as r


OLD = "/nix/store/" + "a" * 32 + "-nixos-system-desktop-26.11"
NEW = OLD.replace("a" * 32, "b" * 32)


def snapshot(current=OLD):
    return {"host": "desktop", "requiredUnits": ["sshd"], "unavailable": [],
            "timestamp": 123, "warnings": ["GPU"], "checks": {
                "sshd": {"restarts": 0}, "NixOS": {"currentPath": current, "defaultPath": OLD},
            }}


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.spec = self.enterContext(patch.object(r.doctor, "local_spec", return_value={"useComin": False}))
        self.health = self.enterContext(patch.object(r.doctor, "snapshot", return_value=snapshot()))
        self.target = self.enterContext(patch.object(r, "candidate", return_value=NEW))
        self.enterContext(patch.object(r, "usable", return_value=True))
        self.enterContext(patch.object(r.maintenance, "lint"))
        self.enterContext(patch.object(r.maintenance, "unit"))
        self.worker = self.enterContext(patch.object(r, "start", side_effect=AssertionError("unexpected trial")))

    def test_read_only_plan_and_pinned_paths(self):
        self.assertEqual(r.plan("desktop")["status"], "ready")
        self.assertIn("reviewed_paths_changed", r.trial("desktop", OLD, NEW)["blockers"])
        with self.assertRaises(ValueError):
            r.trial("desktop", NEW, "")
        self.worker.assert_not_called()

    def test_matching_comin_profile_still_blocks_manual_trial(self):
        self.spec.return_value["useComin"] = True
        self.health.return_value["checks"]["NixOS"].update(defaultSource="comin", systemPath=NEW)
        plan = r.trial("104-vps", NEW, OLD)
        self.assertEqual(plan["blockers"], ["managed_by_comin"])
        self.assertEqual(plan["before"]["default"], OLD)
        self.worker.assert_not_called()

    def test_reject_incomplete_or_competing_baselines(self):
        self.spec.return_value["useComin"] = True
        data = self.health.return_value
        data["unavailable"].append("sshd")
        data["checks"]["NixOS"]["defaultPath"] = NEW
        data["checks"]["/"] = {"critical": True}
        self.assertEqual(set(r.trial("desktop", NEW, OLD)["blockers"]),
                         {"managed_by_comin", "unhealthy_baseline", "no_stable_default", "low_disk_space"})
        self.worker.assert_not_called()

    def test_missing_build_unchanged_target_and_failed_checks_never_start(self):
        self.target.return_value = OLD
        self.assertIn("already_running", r.plan("desktop")["blockers"])
        with patch.object(r, "usable", return_value=False), patch.object(r.Path, "exists", return_value=False):
            self.assertIn("target_not_built", r.plan("desktop")["blockers"])
        with patch.object(r.maintenance, "unit", side_effect=RuntimeError("tests failed")):
            with self.assertRaises(RuntimeError):
                r.trial("desktop", NEW, OLD)
        self.worker.assert_not_called()

    def test_success_and_recovery_are_distinct_and_rechecked(self):
        for result, live, status in [("trial_healthy", NEW, "trial_healthy"),
                                     ("trial_healthy", OLD, "postcheck_failed"),
                                     ("restored", OLD, "restored"), ("restored", NEW, "postcheck_failed"),
                                     ("check_worker", OLD, "failed")]:
            with self.subTest(result=result, live=live):
                after = snapshot(live)
                after["warnings"].extend(["NixOS", "Tailscale"])
                self.health.side_effect = [snapshot(), after]
                self.worker.side_effect = None
                self.worker.return_value = result
                info = r.trial("desktop", NEW, OLD)
                self.assertEqual(info["status"], status)
                self.assertEqual(info["newWarnings"], ["Tailscale"])
                self.assertEqual(info["permanentSwitch"], "not_run")


class RunnerTests(unittest.TestCase):
    def test_reject_cross_host_and_non_store_paths(self):
        with patch.object(r.os, "access", return_value=True), patch.object(r.Path, "is_file", return_value=True):
            self.assertTrue(r.usable(NEW, "desktop"))
            for path in ("/tmp/system", NEW + "/etc", NEW.replace("desktop", "laptop"), NEW + " x"):
                self.assertFalse(r.usable(path, "desktop"))

    def test_waits_on_one_system_service_and_never_retries_on_timeout(self):
        info = {"restore": OLD, "target": NEW, "hostname": "desktop", "requiredUnits": ["sshd"]}
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("systemd-run", 1200)) as run:
            self.assertEqual(r.start(info), "check_worker")
        run.assert_called_once()
        cmd = run.call_args.args[0]
        self.assertIn("--wait", cmd)
        self.assertIn("--expand-environment=no", cmd)
        self.assertEqual(cmd[-4:], ["desktop", OLD, NEW, "sshd"])
        self.assertNotIn("switch", cmd)


# Use the real Bash control flow with only shell builtins and fake commands.
# An empty fake system PATH and fake paths ensure no real host command can run.
STUBS = r"""
mode=$1
shift
mock_current=$2
default=$2
new=$3
checks=0
hostname() { echo desktop; }
readlink() {
  case "$2" in
    /run/current-system) echo "$mock_current" ;;
    /nix/var/nix/profiles/system) echo "$default" ;;
    *) return 1 ;;
  esac
}
sleep() { checks=$((checks+1)); }
timeout() {
  shift 2
  if [[ $1 == systemctl ]]; then
    if [[ $mode == broken-start ]]; then return 1; fi
    echo LoadState=loaded
    echo ActiveState=active
    if [[ $mode == restart && $mock_current == "$new" ]]; then
      echo NRestarts=1
    elif [[ $mode == slow && $mock_current == "$new" && $checks -lt 2 ]]; then
      return 1
    else
      echo NRestarts=0
    fi
    return 0
  fi
  [[ $2 == test && $1 == */bin/switch-to-configuration ]] || return 99
  if [[ $1 == "$new"/bin/* ]]; then
    echo trial
    [[ $mode != partial ]] || return 1
    mock_current=$new
    case "$mode" in
      foreign) mock_current=/unrelated ;;
      profile) default=/another ;;
      failed|restore-fails) return 1 ;;
    esac
  else
    echo restore
    [[ $mode != restore-fails ]] || return 1
    mock_current=$old
  fi
}
"""


class TransactionTests(unittest.TestCase):
    def test_activation_health_failure_and_concurrent_generations(self):
        for mode, code, sequence in [
            ("good", 0, ["trial"]), ("slow", 0, ["trial"]),
            ("broken-start", 20, []), ("failed", 21, ["trial", "restore"]),
            ("restart", 21, ["trial", "restore"]), ("partial", 21, ["trial", "restore"]),
            ("restore-fails", 22, ["trial", "restore"]), ("foreign", 23, ["trial"]),
            ("profile", 23, ["trial"]),
        ]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                result = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-c", STUBS + r.WORKER.read_text(),
                     "fixture", mode, "desktop", directory + "/old", directory + "/new", "sshd"],
                    text=True, capture_output=True, timeout=5, env={"PATH": os.environ["PATH"]},
                )
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout.splitlines(), sequence)
