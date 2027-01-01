"""Synchronize deployment and teardown using only CI job state."""
import os
import json
import time
import sys
import urllib.request
from pathlib import Path

state=Path(os.environ['RUNNER_TEMP'])/'cube-pair'
role=os.environ['ROLE']
slots=json.loads((state/'slots').read_text())
base="https://api.github.com/repos/enonnay/CubeSandbox/actions/runs/"
url=base+os.environ['GITHUB_RUN_ID']+"/attempts/"+os.environ['GITHUB_RUN_ATTEMPT']+"/jobs"
req=urllib.request.Request(url,headers={'Authorization':'Bearer '+os.environ['READ_JOBS']})
step=sys.argv[1]
wait={'Deploy primary':540,'Deploy workers':540,'Benchmark':3050}[step]
needed=slots[1:4] if step=='Deploy workers' else slots[:1]
deadline=time.monotonic()+wait
while time.monotonic()<deadline:
    try:
        with urllib.request.urlopen(req,timeout=10) as f:
            jobs=json.load(f)['jobs']
    except (OSError,ValueError):
        time.sleep(7)
        continue
    done=set()
    for j in jobs:
        if j['name'] not in ['lab-'+i for i in needed]:
            continue
        for s in j['steps']:
            if s['name']==step and s['conclusion']=='success':
                done.add(j['name'])
                break
            if s['conclusion'] in ('failure','timed_out','cancelled'):
                sys.exit('peer failed at '+s['name'])
        else:
            if j['status']=='completed':
                sys.exit('peer ended early')
    if len(done)==len(needed):
        print('CHECK peer stage complete',step)
        sys.exit(0)
    time.sleep(8 if step=='Benchmark' else 5)
sys.exit('peer step timeout')
