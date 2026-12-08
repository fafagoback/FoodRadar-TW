"""Lossless indexable representation of the existing compact MessagePack trees.

No card expansion, no duplicate text/UUID dictionary, no browser decompression.
PostgreSQL can retrieve a child without decoding preceding children. All
compression is native TOAST; the typed tree itself is not a compressed blob.
"""
import struct
from collections.abc import Mapping

WIDTHS=(1,2,4,8)
def width_signed(lo,hi):
    return next(w for w in WIDTHS if -(1<<(8*w-1))<=lo<=hi<(1<<(8*w-1)))
def width_unsigned(hi):
    return next(w for w in WIDTHS if 0<=hi<(1<<(8*w)))
def pack_int(x,w,signed=False):
    return x.to_bytes(w,'big',signed=signed)
def encode(v):
    if v is None:return b'\xa0'
    if v is False:return b'\xa1'
    if v is True:return b'\xa2'
    if type(v) is int:
        if 0<=v<128:return bytes((v,))
        if -32<=v<0:return bytes((127-v,))
        w=width_signed(v,v)
        return bytes((163+WIDTHS.index(w),))+pack_int(v,w,True)
    if type(v) is float:return b'\xa7'+struct.pack('>d',v)
    if type(v) is str:return b'\xa8'+v.encode('utf-8')
    if isinstance(v,(bytes,bytearray,memoryview)):return b'\xa9'+bytes(v)
    is_map=isinstance(v,Mapping)
    if is_map:v=[x for kv in v.items() for x in kv]
    if not isinstance(v,(list,tuple)):raise TypeError(type(v))
    n=len(v)
    if not n:return bytes((171 if is_map else 170,))
    if not is_map and all(type(x) is int for x in v):
        lo,hi=min(v),max(v)
        signed=lo<0
        w=width_signed(lo,hi) if signed else width_unsigned(hi)
        vector=bytes(((180 if signed else 184)+WIDTHS.index(w),))+b''.join(pack_int(x,w,signed) for x in v)
        # One scalar can be encoded as a one-byte vector without an offset table.
        if len(vector)<=n*2+2:return vector
    if not is_map and all(type(x) is float for x in v):
        return b'\xbd'+struct.pack('>'+str(n)+'d',*v)
    children=[encode(x) for x in v]
    total=sum(map(len,children))
    if not is_map and n<=15 and total<=255:
        head=bytes((200+n,));w=1
    else:
        w=width_unsigned(max(total,n))
        if w==8:raise ValueError('node too large')
        head=bytes(((175 if is_map else 172)+WIDTHS.index(w),))+pack_int(n,w)
    offsets=bytearray();end=0
    for child in children[:-1]:
        end+=len(child);offsets+=pack_int(end,w)
    return head+offsets+b''.join(children)
def count(b):
    t=b[0]
    if t in (190,191,192,193):return int.from_bytes(b[1:5],'big')
    if t in (170,171):return 0
    if 201<=t<=215:return t-200
    if 172<=t<=177:
        w=WIDTHS[(t-172)%3];return int.from_bytes(b[1:1+w],'big')
    if 180<=t<=187:return (len(b)-1)//WIDTHS[(t-180)%4]
    if t==189:return (len(b)-1)//8
    raise TypeError('not a container')
def at(b,i):
    t=b[0];n=count(b)
    if not 0<=i<n:raise IndexError(i)
    if t in (190,191,192,193):
        from sql_native_adaptive import at as adaptive_at
        return adaptive_at(b,i)
    if 180<=t<=187:
        w=WIDTHS[(t-180)%4]
        return encode(int.from_bytes(b[1+i*w:1+(i+1)*w],'big',signed=t<184))
    if t==189:return b'\xa7'+b[1+8*i:9+8*i]
    if 201<=t<=215:w=1;h=1
    else:w=WIDTHS[(t-172)%3];h=1+w
    start=h+(n-1)*w
    lo=0 if i==0 else int.from_bytes(b[h+(i-1)*w:h+i*w],'big')
    hi=len(b)-start if i==n-1 else int.from_bytes(b[h+i*w:h+(i+1)*w],'big')
    return b[start+lo:start+hi]
def decode(b):
    t=b[0]
    if t<128:return t
    if t<160:return 127-t
    if t==160:return None
    if t==161:return False
    if t==162:return True
    if 163<=t<=166:return int.from_bytes(b[1:],'big',signed=True)
    if t==167:return struct.unpack('>d',b[1:])[0]
    if t==168:return b[1:].decode('utf-8')
    if t==169:return b[1:]
    vals=[decode(at(b,i)) for i in range(count(b))]
    if t in (171,191,193) or 175<=t<=177:return dict(zip(vals[::2],vals[1::2]))
    return vals
