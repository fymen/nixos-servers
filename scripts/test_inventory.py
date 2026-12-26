"""Migration boundaries use the project inventory, never a global host count."""
import json
import unittest
import inventory
import maintenance
from pathlib import Path


class Boundaries(unittest.TestCase):
    def test_boundaries(self):
        hosts = inventory.load()
        manifest = json.loads((inventory.ROOT / "migration/baseline.json").read_text())
        self.assertEqual(set(hosts), set(manifest["hosts"]))
        for host in hosts:
            self.assertEqual(maintenance.affected(f"hosts/{host}/configuration.nix", hosts), {host})
        for path in ("flake.lock", "migration/artifacts.nix", "new-module.nix"):
            self.assertEqual(maintenance.affected(path, hosts), set(hosts))
        self.assertEqual(maintenance.affected("scripts/comin_accept.py", hosts),
                         {k for k, spec in hosts.items() if spec["useComin"]})

    def test_shared_profiles(self):
        hosts = inventory.load()
        if "vps" in hosts:
            self.assertEqual(maintenance.affected("profiles/server/home.nix", hosts), {"vps", "oracle-vps"})
        else:
            self.assertEqual(maintenance.affected("config/themes/a.nix", hosts), {"desktop"})
