# Xianyu on the Ubuntu VPS

Use the designated Ubuntu VPS. Join the laptop’s Tailnet and enroll the node as `xianyu-ubuntu`.

Install `compose.yaml` and [`xianyu-bootstrap.py`](xianyu-bootstrap.py)
in `/opt/xianyu-auto-reply`. Before starting Compose, load the image built
from the revision pinned in `compose.yaml`. Create the data directories listed
in the file and generate a unique, root-readable initial password in
`/etc/xianyu-auto-reply/admin-password`. The initial account is `admin`.
The database and account cookies are specific to this deployment.

Use an initial password of at least 24 characters. The first startup replaces
the factory password and disables registration and the default login hint
in one transaction. On restore, keep the existing custom password. Verify
that the database contains exactly one admin account and both
`registration_enabled` and `show_default_login_info` are `false`.
The bootstrap stops startup if these checks fail. Review a backup before
making any changes to a restored database.

```sh
sudo docker compose -f /opt/xianyu-auto-reply/compose.yaml up -d
curl -fsS http://127.0.0.1:9000/health
sudo tailscale serve --bg --yes --https=9443 http://127.0.0.1:9000
sudo tailscale serve status
```

Use the HTTPS name reported by Serve to open `/login.html` from Laptop.
If Firefox is already running with a proxy, add that hostname and port to
`network.proxy.no_proxies_on` or activate the matching Laptop configuration.
