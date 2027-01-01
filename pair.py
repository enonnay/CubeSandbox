"""Measure same-run TCP reachability. Never log endpoints or identity tokens."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import datetime
import ipaddress
import json
import os
import re
import socket
import statistics
import subprocess
import time

ROLE = os.environ["ROLE"]
PEER = {"control": "compute", "compute": "control"}[ROLE]
PORTS = {"control": (3010, 8089), "compute": (9999,)}
SESSION = f"cube2655-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
TAG = "tag:cube2655"
SAMPLES = 20


def log(message):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ")
    print(f"CHECK {now} {ROLE} {message}", flush=True)


def address(node):
    for raw in node["TailscaleIPs"]:
        ip = ipaddress.ip_address(raw)
        if ip in ipaddress.ip_network("100.64.0.0/10"):
            return str(ip)
    raise RuntimeError("missing Tailscale IPv4 address")


def discover():
    until = time.monotonic() + 120
    while time.monotonic() < until:
        status = json.loads(subprocess.check_output(["tailscale", "status", "--json"], timeout=8))
        me = status["Self"]
        if me["HostName"] != f"{SESSION}-{ROLE}" or TAG not in (me.get("Tags") or []):
            raise RuntimeError("unexpected local hostname or tag")
        peers = [p for p in (status.get("Peer") or {}).values()
                 if p["HostName"] == f"{SESSION}-{PEER}" and TAG in (p.get("Tags") or [])]
        if len(peers) == 1 and peers[0]["Online"]:
            log("same-run tagged peer online")
            return address(me), address(peers[0])
        time.sleep(2)
    raise RuntimeError("same-run tagged peer unavailable after 120s")


def path(peer):
    result = subprocess.run(["tailscale", "ping", "--c=1", "--timeout=2s",
                             "--until-direct=false", peer], capture_output=True,
                            timeout=6, text=True)
    output = result.stdout
    if " via DERP(" in output:
        return "derp"
    if " via peer-relay(" in output:
        return "peer-relay"
    if re.search(r" via [0-9a-fA-F.:\[\]]+:\d+ in ", output):
        return "direct"
    return "unknown"


def frame(role, port, index):
    return f"{SESSION}/{role}/{port}/{index}".encode().ljust(96, b".")


def receive(s, role, port, index):
    expected = frame(role, port, index)
    if s.recv(len(expected), socket.MSG_WAITALL) != expected:
        raise RuntimeError(f"invalid TCP marker on {port}")


def serve(local, peer, port):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.settimeout(55)
        listener.bind((local, port))
        listener.listen(1)
        conn, (origin, _) = listener.accept()
        with conn:
            if origin != peer:
                raise RuntimeError("unexpected TCP source")
            conn.settimeout(8)
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for i in range(SAMPLES + 1):
                receive(conn, PEER, port, i)
                conn.sendall(frame(ROLE, port, i))
    log(f"TCP inbound {port} verified")


def client(local, peer, port):
    until = time.monotonic() + 40
    while time.monotonic() < until:
        try:
            conn = socket.create_connection((peer, port), 3, source_address=(local, 0))
            break
        except OSError:
            time.sleep(0.5)
    else:
        raise RuntimeError(f"TCP connection failed on {port}")
    with conn:
        conn.settimeout(8)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        rtts = []
        for i in range(SAMPLES + 1):
            start = time.monotonic_ns()
            conn.sendall(frame(ROLE, port, i))
            receive(conn, PEER, port, i)
            if i:  # Exclude the first round trip.
                rtts.append((time.monotonic_ns() - start) / 1e6)
            time.sleep(0.25)
    log(f"TCP outbound {port} samples={len(rtts)} median_ms={statistics.median(rtts):.2f} "
        f"max_ms={max(rtts):.2f}")


def probe(local, peer):
    log(f"initial path={path(peer)}")
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(serve, local, peer, port) for port in PORTS[ROLE]]
        tasks += [pool.submit(client, local, peer, port) for port in PORTS[PEER]]
        routes = Counter()
        for _ in range(6):
            routes[path(peer)] += 1
            time.sleep(1)
        log("path samples " + " ".join(f"{k}={v}" for k, v in sorted(routes.items())))
        for task in tasks:
            task.result()
    log("bidirectional temporary listeners passed")
    time.sleep(3)


if __name__ == "__main__":
    local, peer = discover()
    probe(local, peer)
    from pathlib import Path
    (Path(os.environ["RUNNER_TEMP"]) / "cube-pair/addresses").write_text(f"{local} {peer}\n")
