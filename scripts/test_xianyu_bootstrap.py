"""Only exercise the policy function against a disposable in-memory schema."""
import importlib.util
import os
from pathlib import Path
import sqlite3
import unittest

source = Path(os.environ.get("XIANYU_BOOTSTRAP", Path(__file__).resolve().parents[1]
                             / "deploy/xianyu-ubuntu/xianyu-bootstrap.py"))
spec = importlib.util.spec_from_file_location("xianyu_bootstrap", source)
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE users (username TEXT, password_hash TEXT);
            CREATE TABLE system_settings (key TEXT, value TEXT);
            INSERT INTO system_settings VALUES ('registration_enabled','true'),('show_default_login_info','true');
        """)
        self.initial = bootstrap.password_hash("admin123")
        with self.db:
            self.db.execute("INSERT INTO users VALUES ('admin',?)", (self.initial,))

    def password(self):
        return self.db.execute("SELECT password_hash FROM users").fetchone()[0]

    def test_first_boot_is_idempotent_after_password_change(self):
        bootstrap.secure_admin(self.db, "x" * 32)
        self.assertEqual(self.password(), bootstrap.password_hash("x" * 32))
        bootstrap.secure_admin(self.db, "y" * 32)
        self.assertEqual(self.password(), bootstrap.password_hash("x" * 32))

    def test_missing_setting_rolls_back_first_boot(self):
        with self.db:
            self.db.execute("DELETE FROM system_settings WHERE key='registration_enabled'")
        with self.assertRaises(RuntimeError):
            bootstrap.secure_admin(self.db, "x" * 32)
        self.assertEqual(self.password(), self.initial)
        self.assertEqual(self.db.execute("SELECT value FROM system_settings").fetchone()[0], "true")

    def test_insecure_restore_is_rejected_without_changing_admin(self):
        with self.db:
            self.db.execute("UPDATE users SET password_hash='existing'")
        with self.assertRaises(RuntimeError):
            bootstrap.secure_admin(self.db, "y" * 32)
        self.assertEqual(self.password(), "existing")

    def test_missing_admin_fails_closed(self):
        self.db.execute("DELETE FROM users")
        with self.assertRaises(RuntimeError):
            bootstrap.secure_admin(self.db, "x" * 32)
