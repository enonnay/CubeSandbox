"""Start the pinned second Master on its own runner over the test tailnet."""
import asyncio
import contextlib
import json
import os
import re
import socket
import subprocess as sp
import sys
import time
from pathlib import Path

root=Path(os.environ['GITHUB_WORKSPACE'])
state=Path(os.environ['RUNNER_TEMP'])/'cube-pair'
peers=json.loads((state/'peers').read_text())
primary,replica=peers['control'],peers['replica']
allowed=('base','pr','stop','check')
conf=Path('/usr/local/services/cubetoolbox/CubeMaster/conf.yaml')

def contact(action):
    assert action in allowed and os.environ['ROLE']=='control'
    config=''
    if action in ('pr','base'):
        config=sp.check_output(['sudo','cat',str(conf)],text=True)
        # Only this disposable deployment's generated Master configuration.
        assert re.search(r'(?m)^instance_db_config:',config)
    with socket.create_connection((replica,8090),8,source_address=(primary,0)) as sock:
        sock.settimeout(125)
        sock.sendall((json.dumps([action,config])+'\n').encode())
        result=sock.makefile('rb').readline(256)
        assert result==b'ok\n', 'second Master did not confirm readiness'
    print('CHECK remote',action,'confirmed',flush=True)

def receive():
    assert os.environ['ROLE']=='replica'
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        server.bind((replica,8090))
        server.listen(2)
        print('CHECK isolated replica listener ready',flush=True)
        while True:
            sock,(src,_)=server.accept()
            with sock:
                if src!=primary:
                    continue
                try:
                    sock.settimeout(15)
                    act,body=json.loads(sock.makefile('rb').readline(131072))
                    assert act in allowed
                    if act in ('pr','base'):
                        for port in (3010,3306,6379,8090):
                            with socket.create_connection((primary,port),6):
                                print('CHECK shared service reachable',port,flush=True)
                        body=re.sub(r'(?:127\.0\.0\.1|localhost)(?=:(?:3010|3306|6379|8090)\b)',primary,body)
                        body=re.sub(r'(?m)^( +max_open_conns:).*',r'\g<1> 10',body)
                        body=re.sub(r'(?m)^( +max_idle_conns:).*',r'\g<1> 2',body)
                        for port in (3306,6379):
                            assert f'{primary}:{port}' in body
                        (state/'replica.yaml').write_text(body)
                    if act!='check':
                        sp.run(['bash',str(root/'cluster/replica.sh'),act],timeout=98,check=True)
                    sock.sendall(b'ok\n')
                except Exception as exc:
                    print('ERROR replica',type(exc).__name__,getattr(exc,'errno',None),flush=True)
                    with contextlib.suppress(OSError):
                        sock.sendall(b'failed\n')

async def forward(src,dst):
    try:
        while True:
            b=await src.read(65536)
            if not b:
                break
            dst.write(b)
            await dst.drain()
    except OSError:
        pass
    finally:
        dst.close()

async def share(reader,writer):
    if writer.get_extra_info('peername')[0]!=replica:
        writer.close()
        return
    port=writer.get_extra_info('sockname')[1]
    try:
        r,w=await asyncio.open_connection('127.0.0.1',port)
        await asyncio.gather(forward(reader,w),forward(r,writer))
    except OSError:
        writer.close()

async def services():
    assert os.environ['ROLE']=='control'
    listeners=[]
    for port in (3306,6379,8090,3010):
        with socket.socket() as s:
            s.settimeout(2)
            if s.connect_ex(('127.0.0.1',port)):
                raise RuntimeError('unavailable local service on port '+str(port))
        with socket.socket() as s:
            s.settimeout(2)
            if not s.connect_ex((primary,port)):
                continue
        listeners.append(await asyncio.start_server(share,primary,port))
        print('CHECK restricted database or control listener',port,flush=True)
    (state/'shared.ready').touch()
    await asyncio.Event().wait()

if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1]=='share':
        asyncio.run(services())
    elif sys.argv[1]=='listen':
        receive()
    else:
        contact(sys.argv[1])
