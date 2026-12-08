"""Lossless indexed containers. Preserve scalar bytes and vector encodings exactly.
Only use a new representation when it is smaller than the old representation.
"""
from sql_native_codec import count as old_count, at as old_at
from struct import pack, unpack_from
TAGS=(190,191,192,193)
def uint(b,p,w=4): return int.from_bytes(b[p:p+w],"big")
def count(b): return uint(b,1) if b[0] in TAGS else old_count(b)
def is_container(t): return t in (170,171,189,*range(172,178),*range(180,188),*range(201,216),*TAGS)
def is_map(t): return t in (171,175,176,177,191,193)
def is_mixed(t): return t in (*range(172,178),*range(201,216),*TAGS)
def leb(v):
    out=bytearray()
    while v>=128: out.append((v&127)|128);v>>=7
    out.append(v);return out
def read_leb(b,p):
    v=0
    for i in range(5):
        x=b[p];p+=1;v|=(x&127)<<(7*i)
        if x<128:return v,p
    raise ValueError("oversized varint")
def at(b,i):
    t=b[0]
    if t not in TAGS:return old_at(b,i)
    n=count(b)
    if not 0<=i<n:raise IndexError(i)
    if t in (192,193):
        w=b[5];ref=uint(b,6+i*w,w)
        return at(b[6+n*w:],ref)
    lens_start=9+((n+31)//32)*8
    data_start=lens_start+uint(b,5)
    data_off,len_off=unpack_from(">II",b,9+(i//32)*8)
    p=lens_start+len_off
    for _ in range(i%32):
        ln,p=read_leb(b,p);data_off+=ln
    ln,p=read_leb(b,p)
    return b[data_start+data_off:data_start+data_off+ln]
def plain(children,mp=False):
    n=len(children)
    if not n:return bytes([171 if mp else 170])
    total=sum(map(len,children))
    if not mp and n<=15 and total<=255:
        w=1;h=bytes([200+n])
    else:
        w=1 if max(n,total)<256 else 2 if max(n,total)<65536 else 4
        h=bytes([(175 if mp else 172)+(0 if w==1 else 1 if w==2 else 2)])+n.to_bytes(w,"big")
    off=bytearray();p=0
    for x in children[:-1]:p+=len(x);off+=p.to_bytes(w,"big")
    return h+off+b"".join(children)
def checkpoint(children,mp=False):
    offsets=bytearray();lens=bytearray();off=0
    for i,x in enumerate(children):
        if i%32==0:offsets+=pack(">II",off,len(lens))
        lens+=leb(len(x));off+=len(x)
    return bytes([191 if mp else 190])+pack(">II",len(children),len(lens))+offsets+lens+b"".join(children)
def templates(children,mp=False):
    unique=list(dict.fromkeys(children))
    if len(unique)==len(children):return None
    ids={v:i for i,v in enumerate(unique)}
    w=1 if len(unique)<=256 else 2 if len(unique)<=65536 else 4
    return bytes([193 if mp else 192])+pack(">I",len(children))+bytes([w])+b"".join(ids[x].to_bytes(w,"big") for x in children)+plain(unique)
def rewrite(b):
    t=b[0]
    if not is_mixed(t):return b
    children=[rewrite(at(b,i)) for i in range(count(b))]
    mp=is_map(t)
    base=plain(children,mp)
    candidates=[base]
    if len(children)>=32:
        candidates.append(checkpoint(children,mp))
    if len(children)>=4:
        tpl=templates(children,mp)
        if tpl is not None:candidates.append(tpl)
    best=min(candidates,key=len)
    return best if len(best)<len(b) else b
def verify(a,b):
    if a==b:return
    if not is_mixed(a[0]) or not is_mixed(b[0]) or is_map(a[0])!=is_map(b[0]) or count(a)!=count(b):
        raise ValueError("lossless codec mismatch")
    for i in range(count(a)):verify(at(a,i),at(b,i))
def selftest():
    from sql_native_codec import encode
    for v in [list(range(100)),["same"]*100,["中"*i for i in range(1,150)],{"name":[["same",1]]*100},[None,True,False,-3,1.23456,b"xx"]]:
        a=encode(v);b=rewrite(a);verify(a,b)
        assert len(b)<=len(a)
if __name__=="__main__":selftest()
