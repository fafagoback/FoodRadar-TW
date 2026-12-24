#!/usr/bin/env python3
"""Timed production CPU entry points only, never the release() network/publication wrapper."""
import argparse,json,subprocess,time
from pathlib import Path
from golden import ROOT,CORE,StateCollection,build_native,build_from_native
p=argparse.ArgumentParser();p.add_argument('fixture',type=Path);p.add_argument('work',type=Path);p.add_argument('out',type=Path);p.add_argument('--mode',choices=['cold','prepared'],default='cold');p.add_argument('--cap',type=int,default=25*1024*1024);x=p.parse_args()
read=lambda name:json.loads((x.fixture/(name+'.json')).read_bytes());t=time.perf_counter();s=StateCollection(x.fixture/('state' if x.mode=='cold' else 'prepared-state'),read('plan'))
n=x.work/'native';j=x.work/'projection';j.mkdir(parents=True)
try: build_native(s,n,read('roster'),static=True,direct_static=True)
finally:s.close()
n_done=time.perf_counter()
subprocess.run(['node','--max-old-space-size=4096',ROOT/'frt/sql-serving/project.mjs',n,CORE,j,'--static-only'],check=True)
p_done=time.perf_counter();report=build_from_native(n,j,x.out,max_file_bytes=x.cap)
print('FRT_PYTHON_SHARDS='+json.dumps(dict(report,stages={'native':n_done-t,'projection':p_done-n_done,'shards':time.perf_counter()-p_done})))
