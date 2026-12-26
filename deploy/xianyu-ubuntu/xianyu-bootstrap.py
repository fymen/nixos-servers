import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path


def password_hash(password):
    return hashlib.sha256(password.encode()).hexdigest()


def secure_admin(connection, admin_password):
    """Secure first boot and verify restored databases before the app starts."""
    if len(admin_password) < 24:
        raise RuntimeError("Missing or invalid Xianyu admin password")
    with connection:
        changed = connection.execute(
            "UPDATE users SET password_hash = ? WHERE username = 'admin' AND password_hash = ?",
            (password_hash(admin_password), password_hash("admin123")),
        ).rowcount
        if connection.execute("SELECT COUNT(*) FROM users WHERE username = 'admin'").fetchone() != (1,):
            raise RuntimeError("Expected a single initialized admin account")
        keys = ("registration_enabled", "show_default_login_info")
        if changed:
            connection.execute("UPDATE system_settings SET value = 'false' WHERE key IN (?, ?)", keys)
        # On restoration, never overwrite a custom password or registration policy.
        rows = connection.execute("SELECT key,value FROM system_settings WHERE key IN (?, ?)", keys).fetchall()
        if len(rows) != 2 or dict(rows) != dict.fromkeys(keys, "false"):
            raise RuntimeError("Verify registration and default login settings before starting Xianyu")


def main():
    admin_password = Path("/run/credentials/admin-password").read_text().strip()
    if len(admin_password) < 24:
        raise RuntimeError("Missing or invalid Xianyu admin password")
    # Only real startup imports the application and initializes its schema.
    from db_manager import db_manager

    with closing(sqlite3.connect(db_manager.db_path)) as connection:
        secure_admin(connection, admin_password)


if __name__ == "__main__":
    main()
