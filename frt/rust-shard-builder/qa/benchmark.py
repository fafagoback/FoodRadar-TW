#!/usr/bin/env python3
"""Same-host Linux benchmark. Sequential alternation, 4-core affinity where possible.
Temp metrics sum unique inodes in target scratch, including deleted open temporary files.
Process-tree RSS = a sampled upper sum of RSS (shared pages counted per process, not PSS).
"""
from pathlib import Path
import sys,argparse,time,json,os,resource,subprocess,statistics,platform,hashlib
import psutil
from parity import compare
HERE=Path(__file__).resolve().parent;REPO=HERE.parents[2]; CRATE=HERE.parent
def children(pid):
    try:return [psutil.Process(pid)]+psutil.Process(pid).children(recursive=True)
    except (psutil.Error,FileNotFoundError):return []
def metrics(ps,tmp,state_dir):
    procs=[];rss=0
    for p in ps:
        try:rss+=p.memory_info().rss;procs.append(p.pid)
        except (psutil.Error,FileNotFoundError):pass
    seen={};diskalloc={}
    def add(st):seen[(st.st_dev,st.st_ino)]=st.st_size;diskalloc[(st.st_dev,st.st_ino)]=st.st_blocks*512
    for path in tmp.rglob('*'):
        try:
            if path.is_file():add(path.stat())
        except FileNotFoundError:pass
    for pid in procs:
        try:fds=list(Path(f'/proc/{pid}/fd').iterdir())
        except (OSError,FileNotFoundError):continue
        for fd in fds:
            try:
                dest=os.readlink(fd)
                if dest.endswith(" (deleted)") and (dest.startswith(str(state_dir)+'/') or dest.startswith(str(tmp)+'/')):add(fd.stat())
            except OSError:pass
    return rss,sum(seen.values()),sum(diskalloc.values())
def run_one(engine,num,fixture,root,cpus,cap,interval,binary):
    run=root/f'{engine}-{num}';run.mkdir();tmp=run/'scratch';tmp.mkdir();out=run/'out'
    state = fixture/('prepared-state' if engine=='prepared' else 'state')
    if engine in ('cold','prepared'):args=[sys.executable,'-B',HERE/'build_python.py',fixture,tmp,out,'--mode',engine,'--cap',str(cap)]
    else: args=[binary,'--state',state,'--plan',fixture/'plan.json','--roster',fixture/'roster.json','--repo-root',REPO,'--out',out,'--tmp',tmp,'--threads',str(len(cpus)),'--max-file-bytes',str(cap)]
    timer=time.monotonic;u0=resource.getrusage(resource.RUSAGE_CHILDREN);start=timer()
    maxr=maxt=maxa=0;samples=0
    with (run/'log.txt').open('wb') as log:
        cmd=subprocess.Popen(['taskset','-c',','.join(map(str,cpus)),*map(str,args)],stdout=log,stderr=subprocess.STDOUT,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'))
        while cmd.poll() is None:
            rs,sz,al=metrics(children(cmd.pid),tmp,state);maxr=max(maxr,rs);maxt=max(maxt,sz);maxa=max(maxa,al);samples+=1;time.sleep(interval)
        if cmd.returncode:raise RuntimeError(f'{engine} failed; see {run}/log.txt')
    wall=timer()-start;u1=resource.getrusage(resource.RUSAGE_CHILDREN);cpu=u1.ru_utime+u1.ru_stime-u0.ru_utime-u0.ru_stime
    result=next(json.loads(s.split('=',1)[1]) for s in reversed((run/'log.txt').read_text().splitlines()) if s.startswith(('FRT_RUST_SHARDS=','FRT_PYTHON_SHARDS=')))
    return dict(engine=engine,repetition=num,wall_s=wall,cpu_s=cpu,util_pct=100*cpu/wall,tree_peak_rss_B=maxr,scratch_peak_logical_B=maxt,scratch_peak_allocated_B=maxa,samples=samples,stages=result['stages'],outputs=result,out_dir=str(out))
def main():
    p=argparse.ArgumentParser();p.add_argument('fixture',type=Path);p.add_argument('root',type=Path);p.add_argument('--repeats',type=int,default=3);p.add_argument('--prepared',action='store_true');p.add_argument('--cap',type=int,default=25*1024*1024);p.add_argument('--interval',type=float,default=.02);p.add_argument('--binary',type=Path,default=CRATE/'target/release/frt-shard-builder')
    x=p.parse_args(); fixture=x.fixture.resolve();root=x.root.resolve();root.mkdir(parents=True,exist_ok=False);cpus=sorted(os.sched_getaffinity(0))[:4];eng=['cold','rust','prepared'] if x.prepared else ['cold','rust']
    print('Timing four-thread/cpu runs (excluding build, install, fixture generation).',flush=True)
    runs=[];guards=[];last=None
    for i in range(x.repeats):
        for e in eng[i%len(eng):]+eng[:i%len(eng)]:
            r=run_one(e,i,fixture,root,cpus,x.cap,x.interval,x.binary);runs.append(r);print(e,i,r['wall_s'],flush=True)
        pdir=root/f'cold-{i}/out';rdir=root/f'rust-{i}/out';guard=compare(pdir,rdir,x.cap)
        hs={str(p.relative_to(rdir)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(rdir.rglob('*')) if p.is_file()}
        guard['repeated_rust_byte_identical']=None if last is None else last==hs;last=hs
        if x.prepared: guard['python_cold_vs_prepared_exact']=compare(pdir,root/f'prepared-{i}/out',x.cap)['compressed_bytes_identical']
        guards.append(guard)
    stats={}
    for e in eng:
        rs=[r for r in runs if r['engine']==e];stats[e]={k:statistics.median([r[k] for r in rs]) for k in ['wall_s','cpu_s','util_pct','tree_peak_rss_B','scratch_peak_logical_B','scratch_peak_allocated_B']}
    res=dict(host=dict(os=platform.platform(),cpus=cpus,physical_RAM_B=psutil.virtual_memory().total,interval_s=x.interval),input=json.loads((fixture/'expect.json').read_bytes()),median=stats,runs=runs,parity=guards,deterministic=x.repeats>=2 and all(g['repeated_rust_byte_identical'] for g in guards[1:]))
    (root/'benchmark.json').write_text(json.dumps(res,ensure_ascii=False,indent=2)+'\n');print(json.dumps(stats,indent=2))
    sys.exit(0 if res['deterministic'] and all(g['eligible_to_integrate'] for g in guards) else 1)
if __name__=='__main__':main()
