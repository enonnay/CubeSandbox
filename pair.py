"""Exchange exactly one per-run peer over GitHub Actions, then test direct WG."""
import base64
import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess as sp
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = Path(os.environ["STATE"])
ROLE, PEER = os.environ["ROLE"], os.environ["PEER"]
ADDR = {"control": "10.253.26.1", "compute": "10.253.26.2"}
RUN, ATTEMPT = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
SESSION = f"{RUN}-{ATTEMPT}"
IFACE = "cube2655"


def log(msg):
    print("CHECK", datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ"), ROLE, msg, flush=True)


def wait_for(label):
    name = f"{label}-{ATTEMPT}-{PEER}"
    url = f"https://api.github.com/repos/enonnay/CubeSandbox/actions/runs/{RUN}/artifacts?name={name}"
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + os.environ["GH_READ_TOKEN"],
        "Accept": "application/vnd.github+json",
        "Cache-Control": "no-cache",
    })
    until = time.monotonic() + (120 if label == "key" else 40)
    while time.monotonic() < until:
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                items = json.load(r)["artifacts"]
            if any(a["name"] == name and not a["expired"] for a in items):
                log(f"peer {label} artifact ready in same run")
                return
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError):
            pass
        time.sleep(2)
    raise SystemExit(f"peer {label} unavailable within time limit")


def stun_address(reply, tx):
    if len(reply) < 20:
        return
    kind, length, magic, tid = struct.unpack_from("!HHI12s", reply)
    if (kind, magic, tid) != (0x101, 0x2112A442, tx) or length != len(reply) - 20:
        return
    p = 20
    while p + 4 <= len(reply):
        typ, size = struct.unpack_from("!HH", reply, p)
        p += 4
        if p + size > len(reply):
            return
        if typ == 0x20 and size == 8 and reply[p+1] == 1:
            port, ip = struct.unpack_from("!HI", reply, p+2)
            return str(ipaddress.IPv4Address(ip ^ magic)), port ^ (magic >> 16)
        p += (size + 3) & ~3


def valid(addr, port):
    if not ipaddress.IPv4Address(addr).is_global or not 1024 <= port <= 65535:
        raise SystemExit("unusable public UDP mapping")


def mapping():
    # A STUN binding request discovers only this job's own UDP mapping.
    tx = secrets.token_bytes(12)
    request = struct.pack("!HHI12s", 1, 0, 0x2112A442, tx)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(2)
        s.connect(("stun.cloudflare.com", 3478))
        local_port = s.getsockname()[1]
        for _ in range(3):
            try:
                s.send(request)
                result = stun_address(s.recv(1024), tx)
                if result:
                    break
            except (TimeoutError, ConnectionRefusedError):
                pass
        else:
            raise SystemExit("no STUN binding response within 3 attempts")
    ip, port = result
    valid(ip, port)
    sp.run(["sudo", "wg", "set", IFACE, "listen-port", str(local_port),
            "private-key", str(ROOT / "private")], check=True)
    payload = [SESSION, ROLE, ip, port, (ROOT / "public").read_text().strip()]
    recipient = (ROOT / "peer/recipient").read_text().strip()
    if not re.fullmatch("age1[a-z0-9]{58}", recipient):
        raise SystemExit("unexpected recipient")
    sp.run(["age", "-r", recipient, "-o", str(ROOT / "endpoint.age")],
           input=json.dumps(payload).encode(), check=True)
    log(f"STUN response verified; port preserved={local_port == port}; endpoint sealed")


def handshake():
    sealed = ROOT / "peer/endpoint.age"
    payload = sp.check_output(["age", "-d", "-i", str(ROOT / "identity"), str(sealed)])
    session, role, ip, port, pubkey = json.loads(payload)
    if session != SESSION or role != PEER or len(base64.b64decode(pubkey, validate=True)) != 32:
        raise SystemExit("peer identity mismatch")
    valid(ip, port)
    status = sp.run(["sudo", "wg", "set", IFACE, "peer", pubkey,
                     "endpoint", f"{ip}:{port}", "allowed-ips", ADDR[PEER]+"/32",
                     "persistent-keepalive", "5"], stderr=sp.DEVNULL)
    if status.returncode:
        raise SystemExit("WireGuard peer configuration failed")
    for args in (["addr", "add", ADDR[ROLE]+"/32", "dev", IFACE],
                 ["link", "set", IFACE, "mtu", "1320", "up"],
                 ["route", "add", ADDR[PEER]+"/32", "dev", IFACE]):
        sp.run(["sudo", "ip", *args], check=True)
    log("same-run peer verified; waiting up to 45s for direct WireGuard handshake")
    until = time.monotonic() + 45
    while time.monotonic() < until:
        status = sp.check_output(["sudo", "wg", "show", IFACE, "latest-handshakes"])
        if int(status.split()[1]) > 0:
            log("authenticated WireGuard handshake OK")
            return
        time.sleep(1)
    rx, tx = sp.check_output(["sudo", "wg", "show", IFACE, "transfer"]).split()[1:]
    log(f"handshake timeout latest=0 rx_bytes={int(rx)} tx_bytes={int(tx)}")
    raise SystemExit("no direct WireGuard session; stop before CubeSandbox deployment")


def tcp():
    # Exchange a run-specific marker with the other job in *both* directions.
    ports = {"control": (3010, 8089), "compute": (9999,)}
    seen = set()

    def serve(port):
        with socket.socket() as listener:
            listener.bind((ADDR[ROLE], port))
            listener.listen()
            listener.settimeout(24)
            client, (address, _) = listener.accept()
            with client:
                client.settimeout(4)
                if address == ADDR[PEER] and client.recv(128, socket.MSG_WAITALL) == marker(PEER):
                    client.sendall(marker(ROLE))
                    seen.add(port)

    def marker(role):
        return f"{SESSION}/{role}".encode().ljust(128, b".")

    servers = [threading.Thread(target=serve, args=(p,), daemon=True) for p in ports[ROLE]]
    for thread in servers:
        thread.start()
    for port in ports[PEER]:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((ADDR[PEER], port), timeout=3) as s:
                    s.sendall(marker(ROLE))
                    if s.recv(128, socket.MSG_WAITALL) != marker(PEER):
                        raise SystemExit("peer TCP marker mismatch")
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise SystemExit(f"peer TCP {port} unreachable")
    for thread in servers:
        thread.join(25)
    if seen != set(ports[ROLE]):
        raise SystemExit("missing inbound TCP marker")
    log("bidirectional TCP probes passed (temporary listeners only)")
    time.sleep(3)


if __name__ == "__main__":
    if sys.argv[1] == "wait":
        wait_for(sys.argv[2])
    elif sys.argv[1] == "map":
        mapping()
    elif sys.argv[1] == "connect":
        handshake()
        tcp()
    else:
        raise SystemExit(2)
