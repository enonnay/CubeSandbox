"""Loopback load on the actual CubeAPI and Go handlers. No guests."""
import csv
import json
import math
import os
import secrets
import statistics
import subprocess as sp
import time
import urllib.request
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
out=Path("data")
out.mkdir()
config={'base':('base','plain',2,20,0),'plain':('pr','plain',2,20,0),
        'one':('pr','key',1,20,0),'two':('pr','key',2,20,0),
        'pool':('pr','key',2,4,0),'delay':('pr','key',2,20,2),
        'same':('pr','hot',2,20,0)}
env=dict(os.environ,MYSQL_PASSWORD=secrets.token_hex(20),MYSQL_ROOT_PASSWORD=secrets.token_hex(20),
         GIN_MODE='release',CUBE_API_KEY=secrets.token_hex(24))
db="load2655"
observations=[]

def sql(statement):
    return sp.check_output(['docker','exec','-i',db,'sh','-c',
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot -NB bench'],
        input=statement+'\n',text=True,timeout=20,stderr=sp.DEVNULL).strip()

def get(port,path):
    with urllib.request.urlopen('http://127.0.0.1:%d/%s'%(port,path),timeout=3) as resp:
        return resp.read()

def dbstats():
    text=sql("SHOW GLOBAL STATUS WHERE Variable_name IN ('Innodb_row_lock_time','Innodb_row_lock_waits','Com_commit','Innodb_log_waits','Com_rollback','Innodb_deadlocks')")
    return {k:int(v) for k,v in (s.split('\t') for s in text.splitlines())}

@contextmanager
def launch(ver,n,pool,delay):
    ps=[]
    def start(cmd,port,path,**extra):
        p=sp.Popen(cmd,env=dict(env,**extra),stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        ps.append(p)
        for _ in range(160):
            if p.poll() is not None:
                raise RuntimeError('failed process '+cmd[0])
            try:
                get(port,path)
                return
            except OSError:
                time.sleep(.06)
        raise RuntimeError("timeout "+cmd[0])
    try:
        for i in range(n):
            start(['./handler-'+ver,'-test.run=^TestControlLoad$','-test.timeout=0'],18101+i,'stats',
                BENCH_PORT=str(18101+i),GOMAXPROCS='2',POOL=str(pool//n),PAUSE_MS=str(delay))
        start(['./driver','proxy',str(n)],18100,'probe',GOMAXPROCS='2')
        start(['./cube-api'+('-base' if ver=='base' else ''),'--bind','127.0.0.1:18000','--cubemaster-url',
            'http://127.0.0.1:18100','--worker-threads','4','--log-level','error',
            '--rate-limit-per-sec','500000','--log-dir',str(Path('logs').resolve())],18000,'health')
        yield
    finally:
        for p in reversed(ps):
            if p.poll() is None:
                p.terminate()
        for p in ps:
            p.wait(10)

def drive(mode,c,num,path):
    return int(sp.check_output(['./driver',mode,str(c),str(num),'k'+secrets.token_hex(12),str(path)],
          env=env,timeout=130,text=True).strip())/1e9

def batch(arm,c,r):
    ver,mode,n,pool,delay=config[arm]
    ports=range(18101,18101+n)
    tag=f'r{r}-{arm}-c{c}'
    path=out/(tag+'.csv')
    for port in ports:
        get(port,'hold?hot='+str(int(mode=='hot')))
    for port in ports:
        get(port,'reset')
    def snapshot():
        return [json.loads(get(port,'stats')) for port in ports]
    before=snapshot()
    d0=dbstats()
    count=3*c if mode=='hot' else 3000
    elapsed=drive(mode,c,count,path)
    d1=dbstats()
    after=snapshot()
    counters={k:sum(a[k]-b[k] for a,b in zip(after,before)) for k in before[0] if k not in ('open','peak')}
    rows=list(csv.DictReader(path.open()))
    ordinary=[x for x in rows if x['seq']!='-1']
    replays=[x for x in rows if x['seq']=='-1']
    codes=Counter((x['http']+' '+x['error']).strip() for x in ordinary)
    ids=defaultdict(set)
    for x in ordinary:
        if x['http']=='201' and x['id']:
            ids[x['intent']].add(x['id'])
    expected=count if mode!='hot' else count//c
    replay_ok=sum(x['http']=='201' and ids.get(x['intent'])=={x['id']} for x in replays)
    issues=[]
    progress=codes['409 idempotency_in_progress']
    if len(ordinary)!=count or codes['201']+(progress if mode=='hot' else 0)!=count:
        issues.append('unexpected responses')
    dist=[a['entered']-b['entered'] for a,b in zip(after,before)]
    if counters['entered']!=len(rows) or max(dist)-min(dist)>1:
        issues.append('forwarding count')
    if counters['keyed']!=(len(rows) if mode!='plain' else 0):
        issues.append('header count')
    if counters['admit_failed'] or counters['calls']!=expected:
        issues.append('dispatch count')
    if len(ids)!=expected or len({sid for group in ids.values() for sid in group})!=expected or any(len(s)!=1 for s in ids.values()):
        issues.append('ID mismatch')
    if mode=='hot' and (len(replays)!=expected or replay_ok!=expected):
        issues.append('replay mismatch')
    lat=sorted(int(x['ns'])/1e6 for x in ordinary if x['http']=='201')
    def pct(q):
        return lat[math.ceil(q*len(lat))-1] if lat else None
    row=dict(tag=tag,mode=mode,masters=n,pool=pool,delay=delay,workers=c,count=count,elapsed=elapsed,
        distribution=dist,peaks=[s['peak'] for s in after],poolstats=counters,codes=codes,issues=issues,
        id_count=len(ids),replays=replay_ok,db={k:d1[k]-d0[k] for k in d0},
        avg=statistics.fmean(lat) if lat else None,p95=pct(.95),p99=pct(.99))
    observations.append(row)
    (out/'summary.json').write_text(json.dumps(observations))
    print('STATS',tag,dict(codes),round(count/elapsed,2),counters['calls'],counters['waits'],issues,flush=True)

def run():
    cpu=next(s.split(':',1)[-1].strip() for s in Path('/proc/cpuinfo').read_text().splitlines() if s.startswith('model name'))
    print('CHECK cpu',cpu,'logical',os.cpu_count(),'MemTotal KiB',Path('/proc/meminfo').read_text().split()[1])
    sp.run(['docker','run','-d','--name',db,'-p','127.0.0.1:13306:3306','-e','MYSQL_PASSWORD',
            '-e','MYSQL_ROOT_PASSWORD','-e','MYSQL_USER=trial','-e','MYSQL_DATABASE=bench','mysql:8.0'],
           env=env,check=True,stdout=sp.DEVNULL,timeout=130)
    for _ in range(100):
        try:
            if sql('SELECT 1')=='1':
                break
        except sp.CalledProcessError:
            pass
        time.sleep(1)
    # MySQL starts a temporary socket-only server while initializing.
    import socket
    for _ in range(60):
        try:
            with socket.create_connection(('127.0.0.1',13306),timeout=1) as sock:
                if sock.recv(4):
                    break
        except OSError:
            pass
        time.sleep(1)
    sql(Path('schema.sql').read_text())
    settings=sql('SELECT @@version,@@innodb_flush_log_at_trx_commit,@@sync_binlog,@@log_bin')
    print('CHECK db settings',settings)
    (out/'settings.txt').write_text(settings+'\n')
    for r,order in enumerate(['base plain one two same pool delay','delay pool same two one plain base',
                              'two one plain base delay same pool'],1):
        for arm in order.split():
            ver,mode,n,pool,delay=config[arm]
            with launch(ver,n,pool,delay):
                warm=out/f'warm-r{r}-{arm}.csv'
                drive('plain' if mode=='plain' else 'key',100,400,warm)
                with warm.open() as wf:
                    checks=Counter(row['http'] for row in csv.DictReader(wf))
                print("CHECK warmup",arm,dict(checks),flush=True)
                if checks['201']==0:
                    raise RuntimeError("zero warmup successes")
                for c in ([200,500,1000] if r!=2 else [1000,500,200]):
                    batch(arm,c,r)
    final=sql("SELECT state,count(*),count(distinct sandbox_id) FROM sandbox_create_operation GROUP BY state")
    print('CHECK final SQL records',final)
    (out/'database.txt').write_text(final+'\n')
    assert len(observations)==63
    assert not any(x['issues'] for x in observations)
    expected=4*3*3*3000 + 5*3*400 + 3*3*3
    assert final==f'succeeded\t{expected}\t{expected}',final

try:
    run()
finally:
    sp.run(['docker','rm','-f',db],stdout=sp.DEVNULL,check=False)
