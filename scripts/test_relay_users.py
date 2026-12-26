"""Offline relay tests with synthetic identities and mocked command boundaries."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import relay_users as users


class RelayUsersTests(unittest.TestCase):
    def setUp(self):
        self.clients = [dict(email="client-1", id=str(UUID(int=1)), flow="")]
        self.aliases = {"client-1": "Alice"}

    def change(self, action, label="", name="", host="104-vps"):
        return users.change(host, self.clients, self.aliases, action, label, name)

    def test_allocate_rotate_retire(self):
        original = self.clients[0].copy()
        label = self.change("add", name="Bob")
        first = self.clients[1]["id"]
        self.assertEqual(UUID(first).version, 4)
        self.assertEqual(self.clients[1]["flow"], users.VISION)
        self.change("rotate", label)
        self.assertNotEqual(self.clients[1]["id"], first)
        self.assertEqual(self.clients[1]["email"], label)
        self.assertEqual(self.aliases[label], "Bob")
        self.change("remove", label)
        self.assertEqual(self.clients, [original])
        self.assertEqual(self.change("add", name="Bob"), "client-3")
        with self.assertRaises(users.UserError):
            self.change("rotate", label)

    def test_invalid_operations(self):
        with self.assertRaises(users.UserError):
            self.change("remove", "client-1")
        with self.assertRaises(users.UserError):
            self.change("add", name="ALICE")
        for bad in [dict(self.clients[0], email="client-2"),
                    dict(self.clients[0], id=str(UUID(int=2)))]:
            with self.assertRaises(users.UserError):
                users.validate(self.clients + [bad], dict(self.aliases, **{"client-2": "Bob"}))
        with self.assertRaises(users.UserError):
            users.validate(self.clients, {})

    def test_transport_specific_flows(self):
        ep = {"REALITY": ("192.0.2.1:443", {"security": "reality"})}
        def queries(host, client):
            return {name: parse_qs(urlsplit(uri).query)
                    for name, uri in users.links(host, client, "A #雪", ep)}
        self.assertNotIn("flow", queries("104-vps", self.clients[0])["REALITY"])
        self.change("add", name="Bob", host="racknerd-vps")
        self.assertNotIn("flow", self.clients[-1])
        ep["WebSocket"] = ("example.org:443", {"type": "ws"})
        q = queries("racknerd-vps", self.clients[-1])
        self.assertEqual(q["REALITY"]["flow"], [users.VISION])
        self.assertNotIn("flow", q["WebSocket"])

    def test_export_refuses_overwrite_and_removes_incomplete_files(self):
        with tempfile.TemporaryDirectory() as d, patch.object(users, "profiles", return_value={
                "REALITY": ("example.org:443", {})}):
            folder = Path(d) / "racknerd-vps"
            def export(target):
                users.export(folder, target, {"clients": self.clients}, self.aliases, "client-1")
            with self.assertRaises(FileExistsError):
                export(Path(d))
            with self.assertRaises(users.UserError):
                export(users.ROOT / "forbidden")
            with patch.object(users.subprocess, "run", side_effect=OSError):
                with self.assertRaises(OSError):
                    export(Path(d) / "out")
            self.assertFalse((Path(d) / "out").exists())

    def test_rollback_second_file_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            names, xray = root / "aliases.age", root / "xray.age"
            original = {names: b"old names", xray: b"old clients"}
            for path, value in original.items():
                path.write_bytes(value)
            real_replace = users.replace

            def fail(path, blob):
                if path == xray:
                    raise OSError
                real_replace(path, blob)

            rules = b'{"aliases.age":{"publicKeys":["a","b"]},"xray.age":{"publicKeys":["a","b"]}}'
            with patch.object(users.subprocess, "check_output", return_value=rules), \
                 patch.object(users, "encrypt", return_value=b"new"), \
                 patch.object(users, "replace", side_effect=fail):
                with self.assertRaises(OSError):
                    users.save(root, original, {names: {}, xray: {}}, None)
            for path, value in original.items():
                self.assertEqual(path.read_bytes(), value)
