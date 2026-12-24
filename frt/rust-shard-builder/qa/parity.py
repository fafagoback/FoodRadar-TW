#!/usr/bin/env python3
"""Independent exhaustive comparisons, including identity. Default exit is nonzero on any gate failure."""
from pathlib import Path
import argparse, gzip, hashlib, json, struct, sys
CAP=25*1024*1024
H=lambda b:hashlib.sha256(b).hexdigest()
def view(root,cap):
    raw={}; logical={}; counts={}; g=0; counts_by_type={}; storage={}; links={}
    latest=json.loads((root/'data/latest.json').read_bytes())
    assert latest["manifest"]==f"data/{latest['generation']}/manifest.json.gz"
    data=root/'data'/latest['generation']
    for p in sorted(root.rglob('*')):
        if not p.is_file():continue
        b=p.read_bytes(); assert len(b)<cap,(p,len(b),cap)
        rel=str(p.relative_to(data)) if data in p.parents else str(p.relative_to(root))
        raw[rel]=H(b); typ=rel.split('/')[0] if '/' in rel else rel
        counts[typ]=counts.get(typ,0)+len(b);storage[rel]=len(b)
        if p.suffix=='.gz':
            assert b[0:3]==b'\x1f\x8b\x08' and b[4:8]==b'\0'*4 and b[8]==2,(rel,"gzip header/time/xfl")
            b=gzip.decompress(b);g+=1
        if rel.startswith('links/'):
            v=link_block(b)
            for sid,ords in v.items():
                assert sid not in links,(rel,sid);links[sid]=ords
            logical[rel]=v
        elif rel.endswith('.json.gz') or rel.endswith('.json'):logical[rel]=json.loads(b)
        else:logical[rel]=b.hex()
    m=logical['manifest.json.gz']
    assert m['sha256']==latest['sha256'] and m['generation']==latest['generation']
    nstores=set(); nproducts=set()
    for path,obj in logical.items():
        if not path.startswith('cells/'):continue
        for s in obj['stores']: nstores.add(s[0]); assert len(s)==24
        for sid,rows in obj['items'].items():
            for r in rows:
                assert len(r) in (36,37) and r[4]&1
                assert 0<=r[1]<len(obj['names']) and (r[10] in(-2,-1) or 0<=r[10]<len(obj['descs']))
                assert str(r[3]) in m['prices']
                assert (int(sid),r[0]) not in nproducts;nproducts.add((int(sid),r[0]))
    assert nstores==set(map(int,m['store_cell']));assert all((sid,ord0) in nproducts for sid,records in links.items() for ord0 in records)
    return raw,logical,{"files":len(raw),"gzip":g,"stores":len(nstores),"products":len(nproducts),"cells":len(m["cells"]),"links":sum(map(len,links.values())),"family_bytes":counts,"total_bytes":sum(storage.values()),"max_file":max(storage.values()),"storage":storage}
def link_block(b):
    assert b.startswith(b'FRTL\x01');i=5
    def uint():
        nonlocal i
        n=s=0
        while True:
            assert i<len(b) and s<=63
            v=b[i];i+=1;n|=(v&127)<<s
            if v<128:return n
            s+=7
    n=uint();uids=[b[i+16*k:i+16*(k+1)].hex() for k in range(n)];i+=16*n
    assert len(set(uids))==len(uids)
    o={}
    for _ in range(uint()):
        sid=uint();assert sid not in o;d={};prev=0
        for _ in range(uint()):
            prev+=uint();s,t=uint(),uint();u=b[i:i+16];i+=16
            assert len(u)==16 and prev not in d
            d[prev]=[u.hex(),uids[s],uids[t]]
        o[sid]=d
    assert i==len(b);return o
def diffs(x,y,path='',limit=16):
    if x==y:return []
    if isinstance(x,dict) and isinstance(y,dict):
        r=[]
        for k in list(x)+[k for k in y if k not in x]:
            if k not in x or k not in y:r.append([path+'/'+str(k),'missing',k in x,k in y])
            else:r+=diffs(x[k],y[k],path+'/'+str(k),limit-len(r))
            if len(r)>=limit:return r
        return r
    if isinstance(x,list) and isinstance(y,list):
        if len(x)!=len(y):return [[path+'/length',len(x),len(y)]]
        r=[]
        for i,(a,b) in enumerate(zip(x,y)):
            r+=diffs(a,b,path+'/'+str(i),limit-len(r))
            if len(r)>=limit:break
        return r
    return [[path,str(x)[:100],str(y)[:100]]]
def compare(p,r,cap=CAP):
    ph,pv,pi=view(p,cap);rh,rv,ri=view(r,cap)
    keys=sorted(set(pv)|set(rv)); mismatch=[k for k in keys if ph.get(k)!=rh.get(k)]; d={}
    for k in keys:
        if k not in pv or k not in rv:d[k]=[['file inventory mismatch']]
        elif pv[k]!=rv[k]:d[k]=diffs(pv[k],rv[k])
    # Numerical, decoded public equivalence is separate from identity and compressor equality.
    skips={'manifest.json.gz','data/latest.json'}
    m1=dict(pv['manifest.json.gz']);m2=dict(rv['manifest.json.gz'])
    for k in ('generation','sha256'): m1.pop(k);m2.pop(k)
    semantic=(not (set(d)-skips)) and m1==m2
    nd={k:[pi['family_bytes'].get(k,0),ri['family_bytes'].get(k,0)] for k in sorted(set(pi['family_bytes'])|set(ri['family_bytes']))}
    reg=[k for k,(before,after) in nd.items() if after>before]
    bigger=[k for k in keys if ri['storage'].get(k,0)>pi['storage'].get(k,0)]
    size=not reg and ri['total_bytes']<=pi['total_bytes'] and ri['max_file']<=pi['max_file'] and not bigger
    for m in (pi,ri):m.pop('storage')
    return dict(full_parity=not d,semantic_except_legacy_identity=semantic,compressed_bytes_identical=not mismatch,capacity_gate=size,strict_file_cap=cap,gzip_checks_pass=True,python=pi,rust=ri,family_comparison=nd,files_larger=bigger,larger_families=reg,byte_mismatches=mismatch,decoded_mismatches=d,manifest_nonidentity_diffs=diffs(m1,m2),eligible_to_integrate=(not d and size))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('python',type=Path);p.add_argument('rust',type=Path);p.add_argument('--cap',type=int,default=CAP);p.add_argument('--json',type=Path)
    args=p.parse_args();result=compare(args.python,args.rust,args.cap)
    s=json.dumps(result,ensure_ascii=False,indent=2);print(s)
    if args.json:args.json.write_text(s+'\n')
    sys.exit(0 if result['eligible_to_integrate'] else 1)
