"""Assign the four KVM roles and a remote Master only to peers in this CI attempt."""
import fcntl
import ipaddress
import json
import os
import re
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

if sys.argv[1]!='entries':
    state = Path(os.environ['RUNNER_TEMP'])/'cube-pair'
    session = f"cube2655-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
roles = ['control','b','c','d','replica']

def inventory():
    # Check the KVM CPUID table size before selecting a host for CubeVMM.
    entries = int(subprocess.check_output(["sudo","python3",__file__,"entries"]))
    # Hosts previously observed to reject CubeVMM CPUID construction get the
    # non-guest role first. All four data-plane hosts still need live checks.
    risk = int(bool(re.search(r'AMD EPYC 9V(45|74)', Path('/proc/cpuinfo').read_text())))
    print('CHECK CPUID entries',entries,'previously incompatible model',bool(risk))
    with open(os.environ['GITHUB_OUTPUT'],'a') as f:
        print(f"host={session}-s{os.environ['SLOT']}-k{risk*1000+entries}",file=f)
        print('eligible='+('no' if risk else 'yes'),file=f)

def select_slots(jobs):
    markers={}
    for j in jobs:
        if not re.fullmatch('lab-[0-5]',j['name']):
            continue
        for step in j['steps']:
            if step['name']=='Guest CPU eligible' and step['conclusion'] in ('success','skipped'):
                markers[j['name'][-1]]=step['conclusion']=='success'
    if len(markers)<6:
        return None
    if sum(markers.values())<4:
        raise RuntimeError('fewer than four eligible KVM candidates')
    return sorted(markers,key=lambda s:(not markers[s],s))[:5]

def choose():
    url=('https://api.github.com/repos/enonnay/CubeSandbox/actions/runs/'+
         os.environ['GITHUB_RUN_ID']+'/attempts/'+os.environ['GITHUB_RUN_ATTEMPT']+'/jobs')
    req=urllib.request.Request(url,headers={'Authorization':'Bearer '+os.environ['READ_JOBS']})
    for _ in range(40):
        try:
            with urllib.request.urlopen(req,timeout=8) as f:
                chosen=select_slots(json.load(f)['jobs'])
            if chosen:
                print('CHECK selected hosts',chosen,flush=True)
                with open(os.environ['GITHUB_OUTPUT'],'a') as f:
                    print('participate='+('yes' if os.environ['SLOT'] in chosen else 'no'),file=f)
                return
        except (OSError,ValueError):
            pass
        time.sleep(4)
    raise RuntimeError('missing candidate markers')

def assign():
    for _ in range(100):
        status=json.loads(subprocess.check_output(['tailscale','status','--json'],timeout=8))
        found={}
        for node in [status['Self'],*(status.get('Peer') or {}).values()]:
            name=node['HostName']
            m=re.fullmatch(session+r'-s([0-5])-k([0-9]{1,4})',name)
            if not m or 'tag:cube2655' not in (node.get('Tags') or []):
                continue
            if node!=status['Self'] and not node['Online']:
                continue
            ips=[s for s in node['TailscaleIPs'] if ipaddress.ip_address(s) in ipaddress.ip_network('100.64.0.0/10')]
            assert len(ips)==1 and m[1] not in found
            found[m[1]]=(int(m[2]),ips[0])
        if len(found)==5:
            break
        time.sleep(2)
    assert len(found)==5, "five tagged hosts from this attempt required"
    order=sorted(found,key=lambda s:(found[s][0],s))
    peers={r:found[s][1] for r,s in zip(roles,order)}
    role=roles[order.index(os.environ['SLOT'])]
    assert len(set(peers.values()))==5 and peers[role] in status['Self']['TailscaleIPs']
    (state/'slots').write_text(json.dumps(order))
    (state/'peers').write_text(json.dumps(peers))
    (state/'addresses').write_text(peers[role]+' '+peers['control']+'\n')
    (state/'targets').write_text(' '.join(peers[r] for r in roles[:4])+'\n')
    (state/'replica').write_text(peers['replica'])
    print('CHECK assigned',role,'slots',order,flush=True)
    with open(os.environ['GITHUB_ENV'],'a') as f:
        print('ROLE='+role,file=f)
    with open(os.environ['GITHUB_OUTPUT'],'a') as f:
        print('role='+role,file=f)
    # Restrict incoming application connections to this attempt on tailscale0.
    def rule(*args):
        subprocess.run(['sudo','iptables','-w','-I','INPUT','1',*args],check=True)
    rule('!','-i','lo','-p','tcp','-m','multiport','--dports','3010,3306,6379,8089,8090,9999','-j','DROP')
    for other,addr in peers.items():
        if other==role:
            continue
        ports='9999'
        if role=='control':
            ports='3010,8089' if other!='replica' else '3010,8089,9999,3306,6379,8090'
        elif role=='replica':
            if other!='control':
                continue
            ports='8089,8090'
        elif other not in ('replica','control'):
            continue
        rule('-i','tailscale0','-s',addr,'-d',peers[role],'-p','tcp','-m','multiport','--dports',ports,'-j','ACCEPT')

if __name__=='__main__' and sys.argv[1]=='entries':
    raw = bytearray(8+256*40)
    struct.pack_into("I",raw,0,256)
    with open('/dev/kvm','rb') as fd:
        fcntl.ioctl(fd,0xc008ae05,raw)
    print(struct.unpack_from("I",raw)[0])
elif __name__=='__main__':
    {'inspect':inventory,'choose':choose,'assign':assign}[sys.argv[1]]()
