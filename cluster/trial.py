"""Bounded real-guest create/delete trial on a private, disposable two-node installation."""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from pathlib import Path
import http.client
import json
import math
import os
import re
import statistics
import subprocess as sp
import threading
import time
import uuid

from diagnose import show

ROOT = Path(os.environ["GITHUB_WORKSPACE"])
STATE = Path(os.environ["RUNNER_TEMP"]) / "cube-pair"
NODES = dict(zip((STATE / "targets").read_text().split(), ("A","B","C","D")))
assert len(NODES) == 4 and os.environ["ROLE"] == "control"
CLI = "/usr/local/services/cubetoolbox/CubeMaster/bin/cubemastercli"
TOTAL = 20
owned = set()
lock = threading.Lock()
template = None


def emit(kind, **fields):
    print(kind, json.dumps(fields, separators=(",", ":")), flush=True)


def sql(query):
    cmd = ['docker', 'exec', '-i', 'cube-sandbox-mysql', 'sh', '-c',
           'MYSQL_PWD="$MYSQL_PASSWORD" exec mysql -u"$MYSQL_USER" -NB "$MYSQL_DATABASE"']
    p = sp.run(cmd, capture_output=True, input=query+";\n", text=True, timeout=15)
    if p.returncode:
        show(p.stderr.splitlines())
        raise RuntimeError("MySQL verification failed")
    return [line.split("\t") for line in p.stdout.splitlines()]


def ready():
    for _ in range(40):
        rows = sql("select node_id, healthy, unix_timestamp()-heartbeat_unix from t_cube_node_status where deleted_at is null")
        if {r[0] for r in rows} == set(NODES) and all(h=="1" and abs(int(t))<20 for _,h,t in rows):
            quota = sql("select node_id, quota_cpu, quota_mem_mb, max_mvm_num from t_cube_node_registration where deleted_at is null")
            emit("RESULT", healthy=len(rows), quota_cpu_mem_mvm={NODES.get(r[0], "?"):r[1:] for r in quota})
            return
        time.sleep(2)
    emit("RESULT", registered=len(rows), identities=[NODES.get(r[0],"?") for r in rows], health=[r[1:] for r in rows])
    raise RuntimeError("all registered runner addresses must be healthy")


def storage_ready(port=8089,host="127.0.0.1"):
    # Newly registered compute nodes may not be in the periodic snapshot cache yet.
    for _ in range(8):
        conn = http.client.HTTPConnection(host,port,timeout=25)
        try:
            conn.request("GET", "/cube/snapshot/storage?refresh=true")
            rsp = conn.getresponse()
            data = json.loads(rsp.read()).get("data", [])
        finally:
            conn.close()
        modes = {r["node_id"]:r.get("mode","unknown").lower() for r in data}
        emit("RESULT", storage={NODES.get(n,"?"):m for n,m in modes.items()})
        if set(modes)==set(NODES) and all(m in ("healthy","warn") for m in modes.values()):
            return
        for r in data:
            if r.get("last_error"):
                show(["storage error " + r["last_error"]])
        time.sleep(3)
    raise RuntimeError("all nodes need writable snapshot storage")


def cli(*args):
    p = sp.run(["sudo", CLI, "-a", "127.0.0.1", "--timeout", "6m", "template", *args],
               capture_output=True, text=True, timeout=375)
    if p.returncode:
        show((p.stderr+"\n"+p.stdout).splitlines())
        replica_errors()
        raise RuntimeError("template command failed: " + args[0])
    return p.stdout


def replica_errors():
    if not template or not re.fullmatch(r"[a-zA-Z0-9_-]+", template):
        return
    for node, phase, message in sql("select node_id,last_error_phase, left(error_message,800) "
                                    f"from t_cube_template_replica where template_id='{template}' "
                                    "and deleted_at is null and status='FAILED'"):
        show([f"replica failed on {NODES.get(node,'?')} phase {phase}: {message}"])
        reasons = re.findall(r'cpuid|vcpu|incompatible|permission denied|connection refused|quota|not found|deadline exceeded|timeout|network|unavailable|memory|KVM|artifact|snapshot|internal error|unsupported|failed precondition|invalid argument', message, re.I)
        emit("RESULT", failed_node=NODES.get(node,'?'), phase=phase, reasons=reasons[:12])


def build_template():
    global template
    submitted = cli("create-from-image", "--image", "docker.io/library/debian:bookworm-slim",
                    "--alias", "trial-"+uuid.uuid4().hex[:12], "--writable-layer-size", "1G",
                    "--cpu", "1000", "--memory", "1024", "--enable-inject-envd",
                    "--envd-path", str(ROOT/"bin/cube-envd"), "--expose-port", "49983",
                    "--cmd", "/bin/sh", "--cmd=-c", "--arg", "exec sleep infinity", "--json")
    job = json.loads(submitted)["job"]
    template = job["template_id"]
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", template)
    print("CHECK template submitted", flush=True)
    watched = json.loads(cli("watch", "--job-id", job["job_id"], "--json"))["job"]
    if watched["status"] != "READY":
        show([str(watched.get("error_message"))])
        replica_errors()
        raise RuntimeError("template creation failed")
    retried = False
    for _ in range(75):
        data = sql("select node_id,status,compat_status from t_cube_template_replica "
                   f"where template_id='{template}' and deleted_at is null")
        if {r[0] for r in data if r[1:] == ["READY","OK"]} == set(NODES):
            emit("RESULT", replicas=list(NODES.values()), cpu_millis=1000, memory_mib=1024)
            return
        if any(r[1]=="FAILED" for r in data):
            replica_errors()
            if retried:
                break
            retried = True
            print("CHECK retry failed template replica once")
            repair = json.loads(cli("redo","--template-id",template,"--failed-only","--json"))["job"]
            finished = json.loads(cli("watch","--job-id",repair["job_id"],"--json"))["job"]
            print("CHECK replica retry finished",finished["status"],flush=True)
        time.sleep(2)
    emit("RESULT", replicas=[[NODES.get(r[0],"?"),*r[1:]] for r in data])
    raise RuntimeError("template must be ready and compatible on all nodes")


def call(method, path, body=None, key=None):
    c = http.client.HTTPConnection("127.0.0.1", 3100, timeout=85)
    headers = {"Content-Type":"application/json", "X-API-Key":"trial"}
    if key:
        headers["Idempotency-Key"] = key
    start = time.monotonic_ns()
    try:
        c.request(method, path, body, headers)
        response = c.getresponse()
        raw = response.read()
        elapsed = (time.monotonic_ns()-start)/1e6
        obj = json.loads(raw) if raw else {}
        if response.status >= 400:
            show([obj.get("message","")])
        return response.status, obj.get("sandboxID",""), round(elapsed,3)
    finally:
        c.close()


def create(node):
    body = json.dumps({"templateID":template, "timeout":300, "restartPolicy":"Never",
                       "distributionScope":[node]})
    code, sid, ms = call("POST","/sandboxes",body,str(uuid.uuid4()))
    if code == 201:
        assert re.fullmatch(r"[a-zA-Z0-9_-]+", sid)
        with lock:
            assert sid not in owned
            owned.add(sid)
    return code, sid, ms


def remove(sid):
    status, _, ms = call("DELETE", "/sandboxes/"+sid)
    if status == 204:
        with lock:
            owned.discard(sid)
    return status, ms


def cleanup_check(phase):
    q = ("select count(*) from t_cube_sandbox_spec where deleted_at is null;"
         "select count(*) from t_cube_sandbox_status where deleted_at is null;"
         "select count(*) from t_cube_volume;"
         "select count(*) from sandbox_create_operation where state='succeeded';"
         "select count(*) from sandbox_create_operation where state<>'succeeded'")
    for _ in range(28):
        a,b,v,ok,pending = [int(r[0]) for r in sql(q)]
        if not (a or b or v):
            break
        time.sleep(1)
    emit("RESULT", checkpoint=phase, active_spec=a, active_status=b, volumes=v,
         operations_ok=ok, other_operations=pending)
    if a or b or v or pending:
        raise RuntimeError("unclean checkpoint, stop issuing load")


def warmup():
    try:
        for node in NODES:
            code,sid,ms = create(node)
            emit("RESULT", warmup=NODES[node], status=code, sid=sid, create_ms=ms)
            if code != 201:
                raise RuntimeError("guest smoke check failed")
        for _ in range(20):
            data = sql("select sandbox_id,node_id from sandbox_create_operation where state='succeeded'")
            if {r[0] for r in data}==owned and {r[1] for r in data}==set(NODES):
                break
            time.sleep(1)
        else:
            raise RuntimeError("node assignment mismatch")
        assert int(sp.check_output(["sudo","python3","-c","from witness import count_vms;print(count_vms())"],
                                  cwd=ROOT/"cluster")) >= 1
    finally:
        for sid in list(owned):
            assert remove(sid)[0] == 204
    cleanup_check("warmup")


def stock():
    out = STATE/"stock.json"
    p = sp.run([str(ROOT/"bin/cube-bench"),"--no-tui","-t",template,"-c","4","-n",str(TOTAL),
                "-m","create-delete","-o",str(out),"--api-url","http://127.0.0.1:3100"],
               capture_output=True, text=True, timeout=200, env=dict(os.environ,E2B_API_KEY="trial"))
    if not out.exists():
        show((p.stdout+"\n"+p.stderr).splitlines())
        raise RuntimeError("cube-bench did not produce JSON")
    report = json.loads(out.read_text())
    assert report['config']['concurrency']==4 and len(report['raw'])==TOTAL
    for row in report["raw"]:
        err = row.pop("error", "")
        if err:
            row["category"] = re.findall(r"HTTP \d{3}|130\d{3}|quota|capacity|timeout|refused", err, re.I) or ["other"]
            show([err],1)
        emit("SAMPLE", group="stock", **row)
    emit("STATS", group="stock", summary=report["summary"], create=report["create"], delete=report["delete"])
    cleanup_check("stock")
    return report["summary"]["errors"]


def keyed():
    barrier = threading.Barrier(4, timeout=12)
    def worker(i):
        node = list(NODES)[i%2]
        barrier.wait()
        rows = []
        for j in range(TOTAL//4):
            code,sid,ms = create(node)
            status,delete_ms = remove(sid) if code==201 else (0,0)
            row = dict(seq=4*j+i, target=NODES[node], sid=sid, status=code, delete=status,
                       create_ms=ms, delete_ms=delete_ms)
            emit("SAMPLE", group="keyed", **row)
            rows.append(row)
        return rows
    t = time.monotonic()
    with ThreadPoolExecutor(4) as pool:
        rows = sum(pool.map(worker,range(4)),[])
    seconds = time.monotonic()-t
    good = [r for r in rows if (r["status"],r["delete"])==(201,204)]
    times = sorted(r["create_ms"] for r in good)
    emit("STATS", group="keyed", successful=len(good), errors=len(rows)-len(good),
         elapsed=round(seconds,3), qps=round(len(good)/seconds,3),
         avg=round(statistics.mean(times),3) if good else None,
         p95=times[math.ceil(.95*len(times))-1] if good else None)
    data = sql("select sandbox_id,node_id from sandbox_create_operation where state='succeeded'")
    db = {sid:NODES.get(nid,"?") for sid,nid in data}
    assert all(db.get(r["sid"])==r["target"] for r in good)
    assert len(set(r["sid"] for r in good))==len(good)
    emit("RESULT", succeeded_per_node_including_warmup=dict(Counter(db.values())))
    cleanup_check("keyed")
    return len(rows)-len(good)


def run():
    ready()
    storage_ready()
    build_template()
    storage_ready()
    warmup()
    ready()
    errors = stock()
    ready()
    errors += keyed()
    if errors:
        raise RuntimeError("some operations failed, check sample counts")


if __name__=="__main__":
    try:
        run()
    finally:
        for sid in list(owned):
            try:
                remove(sid)
            except Exception:
                print("CHECK cleanup retry failed")
        if template:
            cli("delete","--template-id",template,"--force")
            print("CHECK template deleted")
        cleanup_check("final")
