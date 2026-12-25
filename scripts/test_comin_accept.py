"""Synthetic Comin snapshots only. Never connect or activate during tests."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import comin_accept as a


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.spec = self.enterContext(patch.object(a.doctor, "local_spec", return_value={
            "useComin": True, "criticalServices": ["xray", "tailscaled"],
        }))
        self.enterContext(patch.object(a.time, "sleep"))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def test_monitor_must_be_fresh_complete_and_local(self):
        with patch.object(a, "HTTPConnection") as http, patch.object(a.time, "time", return_value=100):
            response = http.return_value.getresponse.return_value
            response.status = 200
            for sample, expected in (({"ts": 85, "ready": True, "partial": False}, True),
                                     ({"ts": 50, "ready": True, "partial": False}, False),
                                     ({"ts": 85, "ready": True, "partial": True}, False),
                                     ({"ts": 85, "ready": False, "partial": False}, False),
                                     ({"ready": True}, False), (None, False)):
                response.read.return_value = json.dumps(sample).encode()
                self.assertIs(a.ready(9092, "/api/status"), expected)
                http.assert_called_with("127.0.0.1", 9092, timeout=3)
            response.status = 302
            self.assertFalse(a.ready(4243, "/metrics"))
            http.return_value.getresponse.side_effect = OSError("private")
            self.assertFalse(a.ready(4243, "/metrics"))
            self.assertEqual(http.return_value.close.call_count, http.call_count)

    def test_profile_fetch_status_service_and_metrics_all_required(self):
        path = Path("/nix/store/current")
        commit = "a" * 40
        generation = {"source": {"git": {"selected_commit_id": commit,
                      "selected_branch_name": "deploy/104-vps"}}, "eval_status": "evaluated",
                      "build_status": "built", "out_path": str(path)}
        fetch = {"selected_commit_id": commit}
        payload = {"builder": {"generation": generation}, "fetcher": {"git_repository_status": fetch},
                   "deployer": {"is_suspended": False, "deployment": {"status": "done"}}}
        commands = {"systemctl": "LoadState=loaded\nActiveState=active\nNRestarts=1",
                    "ss": "tcp LISTEN 0 0 127.0.0.1:4243 *:*"}
        def run(exe, *args):
            return json.dumps(payload) if exe == "comin" else commands[exe]

        def profiles(*, use_comin):
            self.assertTrue(use_comin)
            a.doctor.report("NixOS", "test", currentPath=str(path))
            return path

        with patch.object(a.doctor, "generations", side_effect=profiles), \
                patch.object(a.doctor, "run", side_effect=run), patch.object(a, "ready", return_value=True):
            self.assertEqual(a.accept("104-vps", 2), 0)
            for obj, values in ((fetch, {"selected_commit_id": "b" * 40}),
                                (commands, {"ss": "tcp LISTEN 0 0 *:4243 *:*"}),
                                (commands, {"systemctl": "LoadState=loaded\nActiveState=failed"}),
                                (generation, {"out_path": "private"})):
                with patch.dict(obj, values):
                    self.assertEqual(a.accept("104-vps", 2), 1)
        self.assertNotIn("private", self.output.getvalue())

    def test_boot_staging_requires_proven_target_and_healthy_live_services(self):
        git = {"selected_commit_id": "a"*40, "selected_branch_name": "deploy/laptop"}
        generation = {"source": {"git": git}, "build_status": "built", "eval_status": "evaluated",
                      "out_path": "/nix/store/new"}
        deployment = {"status": "done", "operation": "boot", "generation": generation}
        fetch = dict(git)
        payload = {"builder": {"generation": generation}, "fetcher": {"git_repository_status": fetch},
                   "deployer": {"is_suspended": False, "deployment": deployment}}
        state = dict(currentPath="/nix/store/old", bootedPath="/nix/store/old",
                     defaultPath="/nix/store/new", defaultSource="comin")

        def profiles(*, use_comin):
            a.doctor.report("NixOS", "test", state["currentPath"] == state["defaultPath"], **state)
            return Path(state["currentPath"])

        commands = {"systemctl": "LoadState=loaded\nActiveState=active\nNRestarts=0",
                    "ss": "tcp LISTEN 0 0 127.0.0.1:4243 *:*"}
        with patch.object(a.doctor, "generations", side_effect=profiles), patch.object(
                a.doctor, "run", side_effect=lambda cmd, *args: json.dumps(payload) if cmd == "comin"
                else commands[cmd]), patch.object(a, "ready", return_value=True):
            self.assertEqual(a.accept("laptop", 2), 0)
            self.assertIn("pending-boot", self.output.getvalue())
            self.assertNotIn("accepted", self.output.getvalue())
            for obj, change in ((deployment, {"operation": "switch"}), (deployment, {"status": "failed"}),
                                (deployment, {"generation": {}}), (git, {"selected_branch_name": "testing-laptop"}),
                                (fetch, {"selected_commit_id": "b"*40}), (state, {"bootedPath": "/test"}),
                                (state, {"defaultPath": "/other"}), (commands, {"systemctl": ""})):
                with patch.dict(obj, change):
                    self.assertEqual(a.accept("laptop", 2), 1)
            # Comin was just installed with switch. Only the persisted live
            # generation is eligible before the very first reboot.
            with patch.dict(state, bootedPath="/nix/store/initial", systemPath="/nix/store/old"):
                self.assertEqual(a.accept("laptop", 2), 0)
                for obj, change in ((state, {"systemPath": None}), (state, {"bootedPath": None}),
                                    (state, {"currentPath": "/nix/store/test"}),
                                    (state, {"defaultSource": "system"}),
                                    (state, {"defaultPath": "/nix/store/other"}),
                                    (payload["deployer"], {"is_suspended": True}),
                                    (deployment, {"operation": "switch"}),
                                    (deployment, {"generation": {"out_path": "/other"}}),
                                    (fetch, {"selected_commit_id": "b"*40})):
                    with patch.dict(obj, change):
                        self.assertEqual(a.accept("laptop", 2), 1)
            state.update(currentPath="/nix/store/new", bootedPath="/nix/store/new")
            self.assertEqual(a.accept("laptop", 2), 0)
            self.assertIn("accepted host=laptop", self.output.getvalue())

    def test_stable_pair_must_follow_any_interruption(self):
        old = (("1" * 40, "old", [0], False), [])
        good = (("2" * 40, "new", [1], False), [])
        for middle in (old, (("2" * 40, "new", [2], False), []), (good[0], ["NixOS"])):
            with patch.object(a, "sample", side_effect=[good, middle, good]):
                self.assertEqual(a.accept("104-vps", 3), 1)
        with patch.object(a, "sample", side_effect=[old, good, good]) as sample:
            self.assertEqual(a.accept("104-vps", 3), 0)
            self.assertIn("relay-monitor", sample.call_args.args[1])
        self.assertNotIn("old", self.output.getvalue())

    def test_unmanaged_or_unknown_host_never_probed(self):
        with patch.object(a, "sample") as sample:
            with self.assertRaises(ValueError):
                a.accept("desktop")
            self.spec.return_value["useComin"] = False
            with self.assertRaises(ValueError):
                a.accept("104-vps")
            sample.assert_not_called()
