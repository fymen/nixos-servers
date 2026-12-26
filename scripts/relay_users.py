"""Offline management of Xray users. Only ciphertext is written to the checkout."""
import argparse
import base64
import fcntl
from ipaddress import IPv4Address, IPv6Address
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
HOSTS = {"104-vps": "104 VPS", "racknerd-vps": "RackNerd"}
VISION = "xtls-rprx-vision"


class UserError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise UserError(message)


def decrypt(data, identity):
    plain = subprocess.check_output(["age", "-d", "-i", identity], input=data,
                                    stderr=subprocess.PIPE, timeout=30)
    return json.loads(plain)


def encrypt(data, recipients, identity):
    require(len(set(recipients)) >= 2, "Missing host or owner recipient")
    args = ["age"]
    for key in recipients:
        args.extend(["-r", key])
    blob = subprocess.check_output(args, input=json.dumps(data, ensure_ascii=False).encode(),
                                   stderr=subprocess.PIPE, timeout=30)
    require(decrypt(blob, identity) == data, "Encryption round trip failed")
    return blob


def replace(path, blob):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(blob)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def save(folder, original, updates, identity):
    rules = json.loads(subprocess.check_output(
        ["nix-instantiate", "--eval", "--strict", "--json", folder / "secrets.nix"],
        timeout=30))
    keys = rules["xray.age"]["publicKeys"]
    require(set(keys) == set(rules["aliases.age"]["publicKeys"]), "Recipient mismatch")
    encrypted = {k: encrypt(v, keys, identity) for k, v in updates.items()}
    require(all(path.read_bytes() == blob for path, blob in original.items()),
            "Configuration changed while editing")
    # Reserve the label before granting access. An interruption can at worst
    # leave an unused label, never a new client without a name.
    written = []
    try:
        for path, blob in encrypted.items():
            replace(path, blob)
            written.append(path)
    except BaseException:
        for path in reversed(written):
            replace(path, original[path])
        raise


def inbound104(secret):
    entries = [i for i in secret["inbounds"] if i.get("tag") == "reality"]
    require(len(entries) == 1 and entries[0]["protocol"] == "vless" and
            entries[0]["streamSettings"]["security"] == "reality", "Unexpected inbound")
    return entries[0]


def clients_for(host, secret):
    if host == "104-vps":
        return inbound104(secret)["settings"]["clients"]
    return secret["clients"]


def validate(clients, aliases):
    require(all(re.fullmatch(r"client-[1-9][0-9]*", k) and isinstance(v, str) and
                v.strip() and v.isprintable() for k, v in aliases.items()), "Invalid aliases")
    ids = {UUID(c["id"]) for c in clients}
    labels = {c["email"] for c in clients}
    require(len(ids) == len(labels) == len(clients) and labels <= aliases.keys(),
            "Duplicate UUID, duplicate label or missing alias")
    require(all(c.get("flow", "") in ("", VISION) for c in clients), "Unknown flow")


def change(host, clients, aliases, action, label, name):
    if action == "add":
        require(name and name.isprintable() and len(name) <= 80, "Specify NAME (1-80 characters)")
        require(all(aliases[c["email"]].casefold() != name.casefold() for c in clients),
                "Alias already in use")
        number = max((int(k[7:]) for k in aliases), default=0) + 1
        label = f"client-{number}"
        client = dict(email=label, id=str(uuid4()))
        if host == "104-vps":
            client["flow"] = VISION
        clients.append(client)
        aliases[label] = name
    else:
        client = next((c for c in clients if c["email"] == label), None)
        require(client is not None, "Unknown active client")
        if action == "rotate":
            client["id"] = str(uuid4())
        elif action == "remove":
            require(len(clients) > 1, "Refusing to remove the last client")
            clients.remove(client)  # Keep the alias for historical accounting.
        else:
            raise ValueError("Unknown operation")
    validate(clients, aliases)
    return label


def public_key(secret):
    # OpenSSL takes RFC 8410 PKCS#8 DER on stdin and emits SubjectPublicKeyInfo.
    raw = base64.urlsafe_b64decode(secret + "==")
    if len(raw) != 32:
        raise ValueError("Bad REALITY key length")
    der = bytes.fromhex("302e020100300506032b656e04220420") + raw
    pub = subprocess.check_output(
        ["openssl", "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
        input=der, timeout=5)
    if len(pub) != 44 or not pub.startswith(bytes.fromhex("302a300506032b656e032100")):
        raise ValueError("Unexpected X25519 public key")
    return base64.urlsafe_b64encode(pub[-32:]).decode().rstrip("=")


def profiles(folder, secret):
    if folder.name == "104-vps":
        entry = inbound104(secret)
        settings = entry["streamSettings"]["realitySettings"]
        address = str(IPv4Address(entry["listen"]))
        credentials = settings
        endpoints = {}
    else:
        relay = json.loads((folder / "cloudflare.json").read_text())
        host = relay["hostname"]
        address = f"[{IPv6Address(relay['direct_ipv6']['content'])}]"
        entries = json.loads((folder / "xray-template.json").read_text())["inbounds"]
        inbound = {i["tag"]: i for i in entries}
        entry = inbound["reality"]
        settings = entry["streamSettings"]["realitySettings"]
        credentials = secret["reality"]
        path = inbound["websocket"]["streamSettings"]["wsSettings"]["path"]
        # The public endpoint is data in the pinned migration snapshot.
        # Never interpolate user parameters or relay credentials into Nix.
        public_endpoint = subprocess.run(
            ["nix", "eval", "--offline", "--impure", "--json", "--expr",
             "(import ./migration/artifacts.nix).websocket"],
            cwd=ROOT, check=True, capture_output=True, timeout=30,
        )
        endpoint = json.loads(public_endpoint.stdout)
        require(str(IPv4Address(endpoint.removesuffix(":443"))) + ":443" == endpoint,
                "Invalid public relay endpoint")
        endpoints = {"WebSocket": (endpoint, dict(
            type="ws", security="tls", host=host, sni=host, path=path, alpn="http/1.1"))}
    endpoints["REALITY"] = (f"{address}:{entry['port']}", dict(
        type="tcp", security="reality", sni=settings["serverNames"][0], fp="chrome",
        pbk=public_key(credentials["privateKey"]), sid=credentials["shortIds"][0]))
    return endpoints


def links(host, client, alias, endpoints):
    for transport, (address, options) in endpoints.items():
        opts = dict(encryption="none", **options)
        if transport == "REALITY":
            flow = VISION if host == "racknerd-vps" else client.get("flow")
            if flow:
                opts["flow"] = flow
        query = urlencode(opts, quote_via=quote)
        title = quote(f"{HOSTS[host]} {alias} {transport}", safe="")
        yield transport, f"vless://{client['id']}@{address}?{query}#{title}"


def export(folder, output, secret, aliases, selected):
    endpoints = profiles(folder, secret)
    clients = [c for c in clients_for(folder.name, secret)
               if selected in ("all", c["email"])]
    require(clients, "Unknown active client")
    output = output.expanduser().resolve()
    require(not output.is_relative_to(ROOT), "Export outside the checkout")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for client in clients:
            key = client["email"]
            target = output / key
            target.mkdir(mode=0o700)
            with (target / "links.txt").open("x", encoding="utf-8") as out:
                for label, uri in links(folder.name, client, aliases[key], endpoints):
                    out.write(uri + "\n")
                    subprocess.run(["qrencode", "-s", "7", "-o", target / (label + ".png")],
                                   input=uri.encode(), timeout=10, check=True)
    except BaseException:
        shutil.rmtree(output)
        raise
    print(output)


def manage(host, action, identity, label="", name="", output=""):
    require(host in HOSTS, "Unsupported host")
    require(bool(label) == (action in ("remove", "rotate", "export")), "Check USER=client-N")
    require(bool(name) == (action == "add"), "Specify NAME only for add")
    require(not output or action == "export", "OUTPUT only applies to export")
    folder = ROOT / "hosts" / host
    secrets = folder / "secrets"
    xray, names = secrets / "xray.age", secrets / "aliases.age"
    fd = os.open(secrets, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = {path: path.read_bytes() for path in (xray, names)}
        secret, aliases = (decrypt(original[p], identity) for p in (xray, names))
        clients = clients_for(host, secret)
        validate(clients, aliases)
        if action == "list":
            active = {c["email"] for c in clients}
            for key, alias in aliases.items():
                print(key, "active" if key in active else "retired", alias, sep="\t")
        elif action == "export":
            dest = Path(output) if output else (
                Path.home() / ".local/share/relay" / host / f"export-{uuid4().hex[:12]}")
            export(folder, dest, secret, aliases, label)
        else:
            key = change(host, clients, aliases, action, label, name.strip())
            updates = {names: aliases} if action == "add" else {}
            updates[xray] = secret
            save(secrets, original, updates, identity)
            print(host, action, key, "(local ciphertext only, not deployed)")
    finally:
        os.close(fd)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=HOSTS)
    parser.add_argument("action", choices=("list", "add", "rotate", "remove", "export"))
    args = parser.parse_args()
    identity = os.getenv("RELAY_IDENTITY") or "~/.ssh/id_ed25519"
    try:
        manage(args.host, args.action, Path(identity).expanduser(), os.getenv("RELAY_CLIENT", ""),
               os.getenv("RELAY_NAME", ""), os.getenv("RELAY_OUTPUT", ""))
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        # Do not print subprocess arguments, raw config or credentials.
        message = str(exc) if isinstance(exc, UserError) else type(exc).__name__
        sys.exit(f"Relay operation failed ({message}). Check arguments, identity, files and dependencies.")


if __name__ == "__main__":
    main()
