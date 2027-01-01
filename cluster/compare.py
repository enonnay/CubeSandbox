"""Run a balanced crossover on the same disposable hosts, with no changes to the application trees."""
import json
import os
import re
import signal
import subprocess as sp
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
import trial as t

OUT = t.STATE / "public"
OUT.mkdir(exist_ok=True)
TABLE = {  # revision, Masters, target count, key
    "current": ("upstream", 1, 2, False),
    "ancestor": ("base", 1, 2, False),
    "unkeyed": ("pr", 1, 2, False),
    "n1m1": ("pr", 1, 1, True),
    "n2m1": ("pr", 1, 2, True),
    "n1m2": ("pr", 2, 1, True),
    "n2m2": ("pr", 2, 2, True),
}
ORDER = [
    "current ancestor unkeyed n2m1 n1m1 n1m2 n2m2",
    "n2m2 n1m2 n1m1 n2m1 unkeyed ancestor current",
    "ancestor n1m2 n2m2 current n2m1 unkeyed n1m1",
]
process = None
known = set()
history = set()
phase = "setup"
route_log = []


def write(name, obj):
    target = OUT / (name + ".json")
    target.write_text(json.dumps(obj, separators=(",",":")) + "\n")


def path_sample():
    peer = list(t.NODES)[1]
    try:
        st = json.loads(sp.check_output(["tailscale","status","--json"], timeout=5))
        rows = [p for p in (st["Peer"] or {}).values() if peer in p["TailscaleIPs"]]
        if len(rows)==1:
            r = rows[0]
            if r.get("CurAddr"):
                return "direct"
            if r.get("PeerRelay"):
                return "peer-relay"
            if r.get("Relay"):
                return "derp"
    except Exception:
        pass
    return "unknown"


def observe(done):
    while not done.is_set():
        label = phase
        now = time.time_ns()
        route_log.append([label,now,path_sample()])
        done.wait(0.8)


def stop_proxy():
    global process
    if process is not None:
        process.terminate()
        process.wait(timeout=5)
        process = None


def start_proxy(label, masters, nodes, key):
    global process
    stop_proxy()
    trace = t.STATE / (label+".trace")
    with trace.open("x") as f:
        process = sp.Popen([str(t.ROOT/"bin/route"),str(masters),str(nodes),
                            "keyed" if key else "plain", uuid.uuid4().hex],
                           cwd=t.STATE, stdout=f)
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("proxy stopped before test")
        if trace.stat().st_size>0:
            return trace
        time.sleep(.05)
    raise RuntimeError("loopback proxy not ready")


def check_empty(label, wait=12):
    global known
    for i in range(wait+1):
        rows=t.sql("select sandbox_id from t_cube_sandbox_spec where deleted_at is null")
        ids={x[0] for x in rows}
        active,volumes,pending=[int(x[0]) for x in t.sql(
            "select count(*) from t_cube_sandbox_status where deleted_at is null;"
            "select count(*) from t_cube_volume;"
            "select count(*) from sandbox_create_operation where state<>'succeeded'")]
        if not active and not volumes and not pending and ids<=known:
            break
        time.sleep(1)
    if active or volumes or pending:
        t.emit("RESULT",checkpoint=label,active=active,volumes=volumes,pending=pending)
        raise RuntimeError("active data at batch boundary")
    extra=ids-known
    for sid in extra:
        assert re.fullmatch("[a-f0-9]{32}",sid) and sid in history
        code,_,_=t.call("GET","/sandboxes/"+sid)
        t.emit("RESULT",orphan_spec=sid,read_status=code,checkpoint=label)
        if code!=404:
            raise RuntimeError("unexpected remaining sandbox")
    known=ids
    return sorted(ids)


def measure(label, arm, total):
    global phase
    version, masters, nodes, key = TABLE[arm]
    trace = start_proxy(label,masters,nodes,key)
    file = t.STATE / (label+".json")
    phase=label
    begin=time.time_ns()
    args=[str(t.ROOT/"bin/cube-bench"),"--no-tui","-c","4","-n",str(total),
          "-m","create-delete","-t",t.template,"-o",str(file),"--api-url","http://127.0.0.1:3111"]
    p=sp.run(args,env=dict(os.environ,E2B_API_KEY="trial"),capture_output=True,text=True,timeout=150)
    end=time.time_ns()
    phase="checks"
    if not file.exists():
        t.show((p.stdout+"\n"+p.stderr).splitlines())
        raise RuntimeError("no cube-bench result")
    report=json.loads(file.read_text())
    assert report["config"]["concurrency"]==4
    events=[json.loads(l) for l in trace.read_text().splitlines()]
    rows=report["raw"]
    for r in rows:
        error=r.pop("error","")
        if error:
            r["category"]=re.findall(r"HTTP \d{3}|130\d{3}|quota|capacity|timeout|refused",error,re.I) or ["other"]
    dispatch=[x for x in events if x["event"]=="dispatch"]
    creates=[x for x in events if x["event"]=="POST"]
    deletes=[x for x in events if x["event"]=="DELETE"]
    dists=Counter(x["master"] for x in dispatch)
    accepted=[x for x in creates if x["status"] in (200,201)]
    ids={x["id"] for x in accepted}
    result=dict(label=label,arm=arm,version=version,masters=masters,nodes=nodes,keyed=key,
                total=total,start_ns=begin,end_ns=end,summary=report["summary"],
                create=report["create"],delete=report["delete"],samples=rows,events=events)
    write(label,result)
    t.emit("STATS",label=label,success=report["summary"]["successful"],dispatch=dict(dists),
           http=dict(Counter(x["status"] for x in creates)),
           codes=dict(Counter(x["code"] for x in creates if x.get("code"))),
           create=report["create"],qps=report["summary"]["throughput_qps"])
    assert len(creates)==len(rows)==total and len(ids)==len(accepted) and "" not in ids
    assert not history.intersection(ids)
    history.update(ids)
    assert all(x["keyed"]==key and x["has_key"]==key for x in dispatch)
    assert len(dispatch)==total and all(dists[i]==total//masters for i in range(masters))
    assert len(deletes)==len(accepted) and {x["id"] for x in deletes}==ids
    assert all(x["status"] in (200,204) for x in deletes)
    result["remaining_spec"]=check_empty(label)
    if key:
        db={sid:t.NODES.get(n,"?") for sid,n in t.sql(
            "select sandbox_id,node_id from sandbox_create_operation where state='succeeded'")}
        assert all(db.get(x["id"])==x["target"] for x in accepted)
        result["operations_checked"]=len(accepted)
    result["verified"]=True
    write(label,result)
    if not ids:
        raise RuntimeError("zero successful requests in the batch")


def switch(rev, masters):
    stop_proxy()
    sp.run(["bash",str(t.ROOT/"cluster/switch.sh"),rev,str(masters)],check=True,timeout=105)
    t.ready()
    for i in range(masters):
        t.storage_ready(8089+i*10000)


def compare():
    global phase
    done=threading.Event()
    t.ready()
    t.storage_ready()
    t.build_template()
    t.storage_ready()
    t.warmup()
    initial=t.sql("select sandbox_id from sandbox_create_operation where state='succeeded'")
    assert len(initial)==2
    history.update(x[0] for x in initial)
    prev=None
    watcher=threading.Thread(target=observe,args=(done,),daemon=True)
    watcher.start()
    try:
        for j, plan in enumerate(ORDER,1):
            assert set(plan.split())==set(TABLE)
            for arm in plan.split():
                config=TABLE[arm][:2]
                label=f"r{j}-{arm}"
                print("CHECK starting",label,flush=True)
                if prev!=config:
                    phase="switch"
                    switch(*config)
                    prev=config
                measure(label+"-warm",arm,4)
                time.sleep(.6)
                measure(label,arm,100)
                write("network",route_log)
        t.emit("RESULT",all_batches=21,unique_ids=len(history),remaining_spec=sorted(known))
    finally:
        done.set()
        watcher.join(6)
        write("network",route_log)
        stop_proxy()
        switch("stop",1)


if __name__=="__main__":
    try:
        compare()
    finally:
        stop_proxy()
        if t.template:
            t.cli("delete","--template-id",t.template,"--force")
            print("CHECK template deleted")
        t.cleanup_check("final")
