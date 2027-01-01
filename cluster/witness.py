"""Collect only guest identifiers, counts and headroom on the local runner."""
import gzip
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

running = True


def stop(*args):
    global running
    running = False


def count_vms():
    vm = set()
    for p in Path("/proc").glob("[0-9]*/comm"):
        try:
            if "shim" not in p.read_text():
                continue
            for f in (p.parent/"fd").iterdir():
                if "kvm-vm" in os.readlink(f):
                    vm.add(p.parent.name)
        except OSError:
            pass
    return len(vm)


def events():
    folder = Path("/data/log/CubeVmm")
    starts, boots = [], []
    for log in folder.glob("*"):
        if log.is_file():
            opener = gzip.open if log.name.endswith(".gz") else open
            with opener(log, "rt", errors="replace") as f:
                for line in f:
                    match = re.match(r"^([a-f0-9]{32}) ---", line)
                    if not match:
                        continue
                    if "Cube-Hypervisor version" in line:
                        starts.append(match[1])
                    if "Booting VM" in line:
                        boots.append(match[1])
    return starts, boots


def census():
    p = subprocess.run(["/usr/local/bin/cubecli", "cubebox", "ls", "--no-trunc"],
                       timeout=12, capture_output=True, text=True)
    return len(p.stdout.strip().splitlines()[1:]) if p.returncode == 0 else -1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    peak, minimum = 0, 100000
    while running:
        peak = max(peak, count_vms())
        free = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) // 1024
        minimum = min(minimum, free)
        time.sleep(0.25)
    starts, boots = events()
    info = {"max_live_kvm": peak, "min_free_mib": minimum, "vmm": starts, "boot": boots,
            "final_live_kvm": count_vms(), "final_cubelet_rows": census()}
    Path("evidence.json").write_text(json.dumps(info) + "\n")
