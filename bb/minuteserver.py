"""The minute-alert server, from Bluebird's side (step 4 V2). Builder and hourly run only; never on the server.

    python -m bb.minuteserver plan                    what would be created, and the first-boot file's size (no network)
    python -m bb.minuteserver prepare                 reserve its address and firewall, and print its name (no password needed)
    python -m bb.minuteserver create                  make the server (needs the access below; run it with
                                                      `uv run --with bcrypt==4.3.0 --with cryptography python -m ...`)
    python -m bb.minuteserver tidy                    once it answers: take the first-boot file, which holds keys, off Google's side
    python -m bb.minuteserver update --host H         send the current code, signed; the server undoes it if it isn't healthy
    python -m bb.minuteserver ntfy   --host H         move ntfy to the version in config/minuteserver.yaml, in place
    python -m bb.minuteserver front  --host H         bring Caddy and the restart rule up to date (ops/minute/frontdoor.sh). Takes a
                                                      disk copy first and restarts the machine: about 10 minutes, in dry weather
    python -m bb.minuteserver report --host H         read what it sent, held and scored
    python -m bb.minuteserver test   --host H         one test push (--night: as urgent as a tornado warning)"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import io
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from bb import config
from bb.minute import service as V

REPO = Path(__file__).resolve().parent.parent
API = "https://compute.googleapis.com/compute/v1/projects/"
UTC = dt.timezone.utc
LIMIT = 262144          # Google's cap on one metadata value, bytes


def cfg() -> dict:
    return config.load("minuteserver")


def bundle(weights: bool = False) -> bytes:
    """The zip the server runs: the bb.minute package and its two config files. The same files give the same bytes. `weights`: with what the radar
    map ahead of now learned, too big for the first-boot file; a new server draws that map from its first update on."""
    out = io.BytesIO()
    files = [REPO / "bb/__init__.py", *sorted((REPO / "bb/minute").glob("*.py")), REPO / "config/minute.yaml", REPO / "config/minute_fit.json", *([REPO / "bb/minute/ahead.npz"] if weights else [])]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            z.writestr(zipfile.ZipInfo(str(f.relative_to(REPO)), (2026, 1, 1, 0, 0, 0)), f.read_bytes(), zipfile.ZIP_DEFLATED)
    return out.getvalue()


def first_boot(sign_key: str, update_key: str, user_hash: str, server_hash: str, server_pw: str, vapid: tuple[str, str], host: str) -> str:
    """The cloud-init file: installs the web front, ntfy and this program, each under its own user, and shuts every other door."""
    c = cfg()
    t = (REPO / "ops" / "minute" / "first-boot.yaml").read_text()
    fill = {"SIGN_KEY": sign_key, "UPDATE_KEY": update_key, "USER_HASH": user_hash, "SERVER_HASH": server_hash, "SERVER_PW": server_pw,
            "VAPID_PUBLIC": vapid[0], "VAPID_PRIVATE": vapid[1], "BUNDLE": base64.b64encode(bundle()).decode(),
            "REQUIREMENTS": base64.b64encode((REPO / "ops" / "minute" / "requirements.txt").read_bytes()).decode(),
            "WAYBACK": base64.b64encode((REPO / "ops" / "minute" / "wayback.py").read_bytes()).decode(),
            "NTFYUP": base64.b64encode((REPO / "ops" / "minute" / "ntfyup.sh").read_bytes()).decode(),
            "FRONTDOOR": base64.b64encode((REPO / "ops" / "minute" / "frontdoor.sh").read_bytes()).decode(),
            "HOST": host, "TOPIC": c["topic"], "USER": c["user"], "NTFY_VERSION": c["ntfy"]["version"], "NTFY_SHA256": c["ntfy"]["sha256"],
            "UV_VERSION": c["uv"]["version"], "UV_SHA256": c["uv"]["sha256"], "CONTACT": c["contact"]}
    for k, v in fill.items():
        t = t.replace("{{" + k + "}}", v)
    if "{{" in t:
        raise ValueError("an unfilled blank in first-boot.yaml")
    if len(t.encode()) > LIMIT:
        raise ValueError(f"the first-boot file is too big: {len(t.encode())}")
    return t


def vapid() -> tuple[str, str]:
    """A web push key pair (P-256), base64url without padding: (public, private)."""
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ec
    k = ec.generate_private_key(ec.SECP256R1())

    def b(x: bytes) -> str:
        return base64.urlsafe_b64encode(x).rstrip(b"=").decode()
    return (b(k.public_key().public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)),
            b(k.private_numbers().private_value.to_bytes(32, "big")))


def bhash(pw: str) -> str:
    import bcrypt
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(10, prefix=b"2a")).decode()


class NoPassword(OSError):
    """A run treats it like a server that doesn't answer. (It used to be SystemExit, which ends the whole hourly run: JC-FD-1.)"""


def password(name: str = "MINUTE_PASSWORD") -> str:
    pw = os.environ.get(name, "")
    if len(pw) < 10:
        raise NoPassword(f"{name} is missing or shorter than 10 characters")
    return pw


def update_password() -> str:
    pw = password("MINUTE_UPDATE_PASSWORD")
    if pw == os.environ.get("MINUTE_PASSWORD"):
        raise SystemExit("the two passwords are the same: the update one must be its own")
    return pw


def google(method: str, path: str, body: dict | None = None) -> dict | None:
    """One call to Compute Engine inside the server's own project; None when the thing isn't there. The proxy adds the access."""
    req = urllib.request.Request(f"{API}{cfg()['project']}/{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer placeholder"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        raise SystemExit(f"Google said {e.code} to {method} {path}: {e.read().decode(errors='replace')[:400]}") from None


def finish(op: dict, where: str, do, nap=time.sleep, tries: int = 60) -> None:
    """Google answers a change with a job to follow; wait for it, and say so if it failed."""
    for _ in range(tries):
        if op.get("status") == "DONE":
            if op.get("error"):
                raise SystemExit(f"Google couldn't do it: {json.dumps(op['error'])[:400]}")
            return
        nap(3)
        op = do("GET", f"{where}/operations/{op['name']}") or op
    raise SystemExit("Google is still working on it: run this again in a minute")


def host_of(ip: str) -> str:
    """A name for the address. Google's own names can't get a web certificate, so this uses sslip.io, which just spells the address."""
    return ip.replace(".", "-") + ".sslip.io"


def free(c: dict) -> None:
    """Google gives one server a month free, in this size, disk and these regions only."""
    f = c["free"]
    if c["type"] != f["type"] or c["region"] not in f["regions"] or c["disk_gb"] > f["disk_gb"]:
        raise SystemExit("this isn't the free size, disk or region Owner agreed to: ask him")


def network(c: dict) -> str:
    return f"projects/{c['project']}/global/networks/{c['label']}"


def prepare(do=google, nap=time.sleep) -> str:
    """The address, network and firewall, and so the server's name. No password needed. What is already there is kept."""
    c = cfg()
    free(c)
    n, region, net = c["label"], f"regions/{c['region']}", network(c)
    if not do("GET", f"global/networks/{n}"):
        finish(do("POST", "global/networks", {"name": n, "autoCreateSubnetworks": True}), "global", do, nap)
    if not do("GET", f"global/firewalls/{n}-web"):          # a new network lets nothing in; this opens the web and nothing else
        finish(do("POST", "global/firewalls", {"name": f"{n}-web", "network": net, "direction": "INGRESS", "sourceRanges": ["0.0.0.0/0"],
                                               "allowed": [{"IPProtocol": "tcp", "ports": ["80", "443"]}]}), "global", do, nap)
    if not do("GET", f"{region}/addresses/{n}"):
        finish(do("POST", f"{region}/addresses", {"name": n, "networkTier": "STANDARD"}), region, do, nap)
    return do("GET", f"{region}/addresses/{n}")["address"]


def create(do=google, nap=time.sleep) -> dict:
    c = cfg()
    n, zone = c["label"], f"zones/{c['zone']}"
    free(c)
    pw, up, spw = password(), update_password(), secrets.token_urlsafe(24)
    ip = prepare(do, nap)
    if do("GET", f"{zone}/instances/{n}"):
        raise SystemExit(f"it already exists: {host_of(ip)} (use update)")
    boot = first_boot(V.derive(pw, "sign").hex(), V.derive(up, "update").hex(), bhash(pw), bhash(spw), spw, vapid(), host_of(ip))
    finish(do("POST", f"{zone}/instances", {
        "name": n, "machineType": f"{zone}/machineTypes/{c['type']}", "deletionProtection": True, "serviceAccounts": [],
        "disks": [{"boot": True, "autoDelete": True, "initializeParams": {
            "sourceImage": c["image"], "diskSizeGb": str(c["disk_gb"]), "diskType": f"{zone}/diskTypes/pd-standard"}}],
        "networkInterfaces": [{"network": network(c), "accessConfigs": [{"type": "ONE_TO_ONE_NAT", "natIP": ip, "networkTier": "STANDARD"}]}],
        "metadata": {"items": [{"key": "user-data", "value": boot}, {"key": "block-project-ssh-keys", "value": "true"}]}}), zone, do, nap)
    return {"host": host_of(ip), "next": "allow this host in both environments, wait for it to answer, then run tidy"}


def healthy(host: str) -> bool:
    with urllib.request.urlopen(f"https://{host}/minute/health", timeout=30) as r:  # noqa: S310
        return json.loads(r.read()).get("ok") is True


def tidy(host: str, do=google, ok=healthy, nap=time.sleep) -> dict:
    """The first-boot file holds the server's keys and any program on the server could read it back: remove it once setup is done."""
    if not ok(host):
        raise SystemExit("the server isn't healthy yet: its first-boot file stays until it is")
    c = cfg()
    zone, n = f"zones/{c['zone']}", c["label"]
    m = do("GET", f"{zone}/instances/{n}")["metadata"]
    keep = [i for i in m.get("items", []) if i["key"] != "user-data"]
    finish(do("POST", f"{zone}/instances/{n}/setMetadata", {"fingerprint": m["fingerprint"], "items": keep}), zone, do, nap)
    return {"removed": len(m.get("items", [])) - len(keep)}


def front(host: str, do=google, ok=healthy, nap=time.sleep, tries: int = 100) -> dict:
    """Run ops/minute/frontdoor.sh on the server. It goes in as Google's startup script. Delete the disk copy it makes
    first (global/snapshots/<name>) once the server has been well for a night."""
    if not ok(host):
        raise SystemExit("the server isn't healthy, so this is no time to change it")
    c = cfg()
    zone, n = f"zones/{c['zone']}", c["label"]
    snap = f"{n}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
    finish(do("POST", f"{zone}/disks/{n}/createSnapshot", {"name": snap, "storageLocations": [c["region"]]}), zone, do, nap)

    def script(text: str | None) -> None:
        m = do("GET", f"{zone}/instances/{n}")["metadata"]
        keep = [i for i in m.get("items", []) if i["key"] != "startup-script"]
        new = [{"key": "startup-script", "value": text}] if text else []
        finish(do("POST", f"{zone}/instances/{n}/setMetadata", {"fingerprint": m["fingerprint"], "items": keep + new}), zone, do, nap)

    script((REPO / "ops" / "minute" / "frontdoor.sh").read_text())
    said, since = [], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        finish(do("POST", f"{zone}/instances/{n}/reset"), zone, do, nap)
        for _ in range(tries):
            nap(15)
            out = (do("GET", f"{zone}/instances/{n}/serialPort?port=1") or {}).get("contents", "")
            said = [line[line.index("FRONT 2"):].strip() for line in out.splitlines() if "FRONT 2" in line]
            said = [x for x in said if x.split()[1] >= since]          # the port still holds what an earlier run said
            if said and " start " not in said[-1]:
                break
    finally:
        script(None)                       # or it would run again at every restart
    return {"disk_copy": snap, "said": said[-2:], "healthy": ok(host)}


def call(host: str, path: str, body: bytes | None = None, timeout: float = 90) -> dict:
    stamp = str(int(time.time()))
    key = V.derive(update_password(), "update") if path in V.UPDATES else V.derive(password(), "sign")
    sig = V.sign(key, stamp, path, body or b"")
    req = urllib.request.Request(f"https://{host}{path}", data=body, headers={"X-Stamp": stamp, "X-Sign": sig, "User-Agent": "bluebird", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        b = r.read()
    return json.loads(gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b)


def update(host: str, ask=call, nap=time.sleep, tries: int = 20, weights: bool = True) -> dict:
    """Send the code, then wait until the server says the new copy is healthy or that it went back."""
    new = ask(host, "/minute/bundle", bundle(weights))["release"]
    h: dict = {}
    for _ in range(tries):
        nap(30)
        try:
            h = ask(host, "/minute/report")["health"]
        except OSError:
            continue                       # restarting
        if h.get("release") == new and h.get("healthy"):
            return {"release": new, "result": "healthy"}
        if h.get("rolled_back") == new:
            return {"release": new, "result": "undone: it wasn't healthy in time", "running": h.get("release")}
    return {"release": new, "result": "no answer yet", "last": h}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minuteserver", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["plan", "prepare", "create", "tidy", "update", "ntfy", "front", "report", "test"])
    ap.add_argument("--code-only", action="store_true", help="for a server too old to take the weights: update again without this after")
    ap.add_argument("--night", action="store_true")
    ap.add_argument("--host", default=cfg().get("host") or "")
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        t = first_boot("0" * 64, "0" * 64, "x" * 60, "x" * 60, "x" * 32, ("x" * 87, "x" * 43), "1-2-3-4.sslip.io")
        print(json.dumps({"bundle_bytes": len(bundle()), "first_boot_bytes": len(t.encode()), "limit": LIMIT, **cfg()}, default=str))
    elif a.cmd == "prepare":
        print(json.dumps({"host": host_of(prepare())}))
    elif a.cmd == "create":
        print(json.dumps(create()))
    elif a.cmd == "tidy":
        print(json.dumps(tidy(a.host)))
    elif a.cmd == "update":
        print(json.dumps(update(a.host, weights=not a.code_only)))
    elif a.cmd == "front":
        print(json.dumps(front(a.host)))
    elif a.cmd == "test":
        print(json.dumps(call(a.host, "/minute/test", json.dumps({"night": a.night}).encode())))
    elif a.cmd == "ntfy":
        n = cfg()["ntfy"]
        print(json.dumps(call(a.host, "/minute/ntfy", json.dumps({"version": n["version"], "sha256": n["sha256"]}).encode())))
    else:
        print(json.dumps(call(a.host, "/minute/report"), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
