"""Print bounded, redacted local diagnostics only."""
from pathlib import Path
import re
import json
import subprocess
import sys


def show(lines, limit=4):
    selected = []
    for line in lines:
        if line.startswith("{"):
            try:
                entry = json.loads(line)
                line = str(entry.get("LogContent","")) + " " + str(entry.get("error",""))
            except ValueError:
                continue
        if "cfg:{" in line or "record not found" in line:
            continue
        if not re.search(r'fail|warn|error|fatal|panic|unavailable|denied|exit code|invalid|unsupported|refused|not found|timeout|unable|cpuid|vcpu|no healthy|not ready|mismatch|deadlock|too many|cannot|missing|incompatib', line, re.I):
            continue
        if re.search(r'(auth|credential|passw|secret|cookie|token|signature|d[sS]n|private|access.key|bearer|tskey|::|request.body|headers|set-cookie|api.key)', line, re.I):
            continue
        line = re.sub(r'https?://\S+|(?:\d{1,3}\.){3}\d{1,3}', '[redacted]', line)
        line = re.sub(r'[\w+/=-]{32,}', '[redacted]', line)
        line = re.sub(r'[\x00-\x1f]', ' ', line)
        selected.append(line[:300])
    for line in selected[-limit:]:
        print("DIAG", line, flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        show(Path(sys.argv[1]).read_text(errors="replace").splitlines(), 9)
    for service in ["cubelet", "cubemaster", "cubeops", "cube-templatecenter", "cube-api"]:
        name = "cube-sandbox-" + service
        state = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True)
        print("DIAG", service, state.stdout.strip())
        recent = subprocess.run(["journalctl", "-u", name, "-n", "25", "--no-pager"],
                                capture_output=True, text=True)
        show(recent.stdout.splitlines(), 2)
    for name in ["CubeVmm", "Cubelet", "CubeMaster", "CubeTemplateCenter", "CubeOps"]:
        base = Path("/data/log") / name
        if not base.is_dir():
            continue
        logs = sorted(base.rglob("*.log"), key=lambda x: x.stat().st_mtime)
        for f in logs[-3:]:
            with f.open("rb") as data:
                data.seek(max(0, f.stat().st_size - 500000))
                lines = data.read().decode(errors="ignore").splitlines()
                show(lines, 3)
                show([l for l in lines if re.search(r'cpuid|vcpu|configure.*fail|fail.*(kvm|vmm)|kvm_set|invalid argument',l,re.I)], 4)
