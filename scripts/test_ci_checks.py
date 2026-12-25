"""Offline coverage for redaction, fail-closed scanning and dry-run summaries."""
from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ci_checks as ci


class SeedComparison(unittest.TestCase):
    def setUp(self):
        self.hosts = sorted(ci.SERVER_NAMES)
        self.rows = {h: {"drvPath": "synthetic-" + h, "outPath": "output-" + h} for h in self.hosts}
        self.manifest = dict(schema=1, source=dict(repository=ci.LEGACY_REPO, commit=ci.LEGACY_REV),
                             hosts={h: dict(drvSha256=hashlib.sha256(r["drvPath"].encode()).hexdigest())
                                    for h, r in self.rows.items()})
        self.env = self.enterContext(patch.dict(os.environ, CI_BASE=ci.SEED, GITHUB_STEP_SUMMARY=""))
        self.git = self.enterContext(patch.object(ci.maintenance, "run"))
        self.systems = self.enterContext(patch.object(ci, "systems", return_value=self.rows))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.pin = self.enterContext(patch.object(ci, "SEED_MANIFEST", self.pin_fixture()))

    def pin_fixture(self):
        raw = json.dumps(self.manifest).encode()
        self.git.return_value.stdout = raw
        return hashlib.sha256(raw).hexdigest()

    def test_seed_only_reads_the_verified_git_object_and_restricted_hosts(self):
        self.assertEqual(ci.cost_report(True), 0)
        self.assertIn("matched all four", self.output.getvalue())
        self.assertEqual(self.git.call_args_list[0].args[0],
                         ["git", "--no-replace-objects", "merge-base", "--is-ancestor", ci.SEED, "HEAD"])
        self.assertEqual(self.git.call_args.args[0], [
            "git", "--no-replace-objects", "cat-file", "blob", ci.SEED + ":migration/baseline.json"])
        self.assertTrue(all(c.kwargs["quiet"] for c in self.git.call_args_list))
        self.assertEqual([c.args[0] for c in self.systems.call_args_list],
                         ["github:fymen/play-with-nixOS/" + ci.LEGACY_REV, "."])
        for call in self.systems.call_args_list:
            self.assertEqual(set(call.args[1]), ci.SERVER_NAMES)

    def test_invalid_seed_or_private_scope_cannot_request_any_system(self):
        for hosts in ([], self.hosts[:-1], self.hosts + ["desktop"], self.hosts + ["vps"]):
            with self.assertRaises(ValueError):
                ci.seed_systems(hosts)
        self.git.return_value.stdout += b" "
        self.assertEqual(ci.cost_report(True), 1)
        self.manifest["source"]["repository"] = "other/private"
        with patch.object(ci, "SEED_MANIFEST", self.pin_fixture()):
            self.assertEqual(ci.cost_report(True), 1)
        self.systems.assert_not_called()
        self.assertNotIn("private", self.output.getvalue())

    def test_all_legacy_derivations_must_match_before_candidate_preview(self):
        for host in self.hosts:
            with patch.dict(self.rows[host], drvPath="private"), patch.object(ci, "preview") as preview:
                self.systems.reset_mock()
                self.assertEqual(ci.cost_report(True), 1)
                self.assertEqual(self.systems.call_count, 1)
                preview.assert_not_called()
        self.assertNotIn("private", self.output.getvalue())
        self.assertIn("::error", self.output.getvalue())

    def test_unavailable_estimate_or_missing_baseline_never_passes_seed(self):
        with patch.object(ci, "preview", side_effect=RuntimeError("private")):
            self.assertEqual(ci.cost_report(True), 1)
        self.systems.side_effect = RuntimeError("private")
        for base in (ci.SEED, "a"*40, "", "invalid"):
            self.assertEqual(ci.cost_report(True, base=base), 1)
        self.git.side_effect = RuntimeError("private")
        self.assertEqual(ci.cost_report(True), 1)
        self.assertNotIn("private", self.output.getvalue())

    def test_subsequent_base_never_falls_back_to_legacy(self):
        self.git.return_value.stdout = b"/synthetic/.git\n"
        base = "a"*40
        with patch.object(ci, "seed_systems") as seed:
            self.assertEqual(ci.cost_report(True, base=base), 0)
            self.assertEqual(self.systems.call_args_list[0].args[0],
                             "git+file:///synthetic?rev=" + base + "&allRefs=1")
            self.systems.side_effect = ValueError("private")
            self.assertEqual(ci.cost_report(True, base=base), 1)
            seed.assert_not_called()


class GuardTests(unittest.TestCase):
    def test_invalid_base_never_becomes_a_git_argument(self):
        for bad in ("-p", "f" * 39, "x" * 40, "0" * 40 + "\n"):
            with patch.dict(os.environ, CI_BASE=bad), self.assertRaises(ValueError):
                ci.baseline()
        with patch.dict(os.environ, CI_BASE="0" * 40):
            self.assertEqual(ci.baseline(), "")

    def test_scan_checks_snapshot_and_range_and_suppresses_output(self):
        for code in (0, 1, 23):
            with self.subTest(code=code), redirect_stdout(StringIO()) as output, patch.object(
                ci.subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0),
                    subprocess.CompletedProcess([], code, "private", "private")]
            ) as run:
                self.assertEqual(ci.scan("f" * 40), int(code != 0))
                first, second = run.call_args_list
                self.assertEqual(first.args[0][1], "dir")
                self.assertIn("--log-opts=" + "f" * 40 + "..HEAD", second.args[0])
                for call in run.call_args_list:
                    self.assertIn("--redact=100", call.args[0])
                    self.assertIn("--ignore-gitleaks-allow", call.args[0])
                    self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
                    self.assertEqual(call.kwargs["stdout"], subprocess.DEVNULL)
                    self.assertGreater(call.kwargs["timeout"], 0)
                self.assertNotIn("private", output.getvalue())

    def test_advisories_and_summary_are_sanitized(self):
        plan = {"buildCount": 19, "fetchCount": 1, "download": "1023 MiB", "heavyCandidates": []}
        self.assertEqual(ci.estimate(plan)[1], [])
        plan.update(buildCount=20, download="1.0 GiB", heavyCandidates=["private"])
        self.assertEqual(len(ci.estimate(plan)[1]), 3)
        self.assertEqual(ci.estimate(dict(plan, download="private"))[0], "unknown")
        with tempfile.TemporaryDirectory() as root, redirect_stdout(StringIO()) as output, \
                patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(Path(root) / "report"),
                           GITHUB_OUTPUT=str(Path(root) / "outputs"), LAPTOP_BEFORE=""), \
                patch.object(ci, "compare", return_value=self.snapshots()) as compare, \
                patch.object(ci.maintenance, "cost", side_effect=RuntimeError("private")) as cost:
            self.assertEqual(ci.cost_report(True, base="a"*40), 0)
            public = set(ci.vps_plan.SYSTEMS) - {"desktop"}
            self.assertEqual(set(compare.call_args.args[1]), public)
            self.assertEqual({c.args[0] for c in cost.call_args_list}, public)
            self.assertIn("::warning", output.getvalue())
            text = (Path(root) / "report").read_text()
            self.assertNotIn("private", text)
            self.assertNotIn("desktop", text)
            self.assertFalse((Path(root) / "outputs").exists())

    def snapshots(self):
        return [{h: {"outPath": v, "drvPath": v+".drv"} for h in ci.vps_plan.SYSTEMS}
                for v in ("old", "new")]

    def test_local_gate_fails_closed_including_private_host(self):
        with redirect_stdout(StringIO()) as output, patch.object(ci, "compare", return_value=self.snapshots()), \
                patch.object(ci.maintenance, "cost", side_effect=RuntimeError("private")) as cost:
            self.assertEqual(ci.cost_report(False, base="a"*40, gate=True), 1)
            self.assertEqual(cost.call_count, len(ci.vps_plan.SYSTEMS))
            self.assertTrue(all(c.kwargs["cache"] for c in cost.call_args_list))
            self.assertIn("estimate unavailable", output.getvalue())
            self.assertNotIn("private", output.getvalue())
        self.assertEqual(ci.cost_report(False, base="", gate=True, emit=False), 1)

    def test_equal_outputs_skip_cache_probes_and_stale_deployment_gets_compared(self):
        old, new = self.snapshots()
        with patch.object(ci, "compare", return_value=(new, new)), patch.object(ci.maintenance, "cost") as cost:
            self.assertEqual(ci.cost_report(False, base="a"*40, gate=True, emit=False), 0)
            cost.assert_not_called()
        with tempfile.TemporaryDirectory() as root, redirect_stdout(StringIO()), patch.dict(
                os.environ, GITHUB_STEP_SUMMARY="", GITHUB_OUTPUT=str(Path(root)/"out"), LAPTOP_BEFORE="b"*40), \
                patch.object(ci, "compare", side_effect=[(dict(new), new), (old, new)]) as compare, \
                patch.object(ci.maintenance, "cost", side_effect=ValueError) as cost:
            ci.cost_report(True, base="a"*40)
            self.assertEqual(compare.call_count, 1)
            self.assertEqual(cost.call_count, 0)
            self.assertFalse((Path(root)/"out").exists())

    def test_nix_output_and_derivation_are_preserved(self):
        path = "/nix/store/" + "a"*32 + "-nixos-system-laptop-26.11"
        data = {"laptop": {"drvPath": path + ".drv", "path": path}}
        with patch.object(ci.maintenance, "run", return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(data).encode())) as run:
            self.assertEqual(ci.systems(".", ["laptop"])["laptop"]["outPath"], path)
            command = run.call_args.args[0]
            self.assertIn("path = t.outPath", command[-1])
            self.assertNotIn("desktop", command[-1])
            self.assertIn("--no-update-lock-file", command)

    def test_new_hash_even_at_equal_counts_and_large_download_is_advisory(self):
        old, new = (a["vps"] for a in self.snapshots())
        for key, approved in (("heavy", False), ("unknown", False), ("assembly", True), ("source", True)):
            plans = [dict(derivations=[h+"-same.drv", "shared.drv"], fetchPaths=[h, "shared"],
                          download="2 GiB") for h in ("old", "new")]
            counts = dict.fromkeys(ci.CATEGORIES, 0)
            counts[key] = 1
            with patch.object(ci.maintenance, "cost", side_effect=plans), \
                    patch.object(ci, "categories", return_value=counts) as probe:
                row, flags, safe = ci.preview("vps", old, new)
                probe.assert_called_once_with({"new-same.drv"})
                self.assertTrue(row.endswith("1 | 2 GiB"))
                self.assertIn("large download", flags)
                self.assertEqual(safe, approved)

    def test_cache_warning_requires_a_clean_retry(self):
        warning = ci.maintenance.CacheUnavailable
        with patch.object(ci.maintenance, "cost", side_effect=[warning, "clean"]):
            self.assertEqual(ci.plan("laptop", "test"), "clean")
        with patch.object(ci.maintenance, "cost", side_effect=warning) as run, self.assertRaises(warning):
            ci.plan("laptop", "test")
        self.assertEqual(run.call_count, 2)

    def test_types_use_evidence_and_preserve_uncertainty(self):
        def check(name, **attrs):
            return ci.classify({"name": name, "structuredAttrs": {"buildCommand": "x", **attrs},
                                "inputs": {"drvs": {"hash-stdenv-linux-no-cc.drv": {}}}})
        self.assertEqual(check("emacs-nox-with-packages-31.1"), "wrapper")
        self.assertEqual(check("emacs-packages-deps"), "wrapper")
        self.assertEqual(check("linux-6.18.68", src="source"), "heavy")
        self.assertEqual(check("emacs-nox-31.1", src="source"), "heavy")
        self.assertEqual(check("unit-firefox.service"), "config")
        self.assertEqual(check("unit-firefox.service", src="private"), "source")
        self.assertEqual(check("initrd-linux-6.18.68"), "assembly")
        self.assertEqual(check("nixos-system-laptop-26.11"), "assembly")
        self.assertEqual(check("unidentified"), "unknown")
        self.assertFalse(ci.maintenance.heavy_source("linux-6.18.68-modules-shrunk"))
        with self.assertRaises(ValueError):
            ci.maintenance.parse_plan("warning: unable to download a cache entry")
        with self.assertRaises(ValueError):
            ci.categories({"unexpected.drv"})
