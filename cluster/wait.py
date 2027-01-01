"""Only consult job state for this run; don't share any service credentials."""
import json
import os
import sys
import time
import urllib.request

role = os.environ["ROLE"]
peer = {"control": "compute", "compute": "control"}[role]
url = ("https://api.github.com/repos/enonnay/CubeSandbox/actions/runs/"
       + os.environ["GITHUB_RUN_ID"] + "/attempts/" + os.environ["GITHUB_RUN_ATTEMPT"] + "/jobs")
step = sys.argv[1]
req = urllib.request.Request(url, headers={"Authorization": "Bearer " + os.environ["READ_JOBS"]})
deadline = time.monotonic() + (1370 if step == "Trial" else 435)
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(req, timeout=10) as f:
            jobs = json.load(f)["jobs"]
    except (OSError, ValueError):
        time.sleep(5)
        continue
    for job in jobs:
        if job["name"] != f"probe ({peer})":
            continue
        for s in job["steps"]:
            if s["name"] == step and s["conclusion"] == "success":
                print("CHECK peer completed", step)
                sys.exit(0)
            if s["conclusion"] in ("failure", "cancelled", "timed_out"):
                sys.exit("peer failed during " + s["name"])
        if job["status"] == "completed":
            sys.exit("peer stopped before " + step)
    time.sleep(5)
sys.exit("peer step timeout: " + step)
