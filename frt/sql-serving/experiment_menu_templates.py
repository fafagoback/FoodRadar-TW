"""Cross-store menu templates. Exact normalized fields, ordered reconstruction.
All candidate tables use PostgreSQL TOAST; no external compressed blobs in reads.
"""
import collections, hashlib, json, pathlib, zlib
from experiment_global_normalization import align, packed, restore_py, signatures

FIELDS=("product_ids","category_ids","price_ids","flags","discount_pct","savings","verified_pct","seen_ids","first_ids")
TYPES=("integer",)+("smallint",)*8

def fingerprint(pairs):
    return hashlib.sha256(json.dumps(pairs,separators=(",",":")).encode()).digest()

def patch(base,actual,mp):
    out=[]
    for b,a in zip(base,actual):
        expected=b if mp is None else [b[i-1] if i else None for i in mp]
        pos=[];vals=[]
        for i,(x,y) in enumerate(zip(expected,a),1):
            if x!=y:pos.append(i);vals.append(y)
        if not pos:out.extend([[],[]])
        elif len(pos)*2>=len(a) or len(packed([pos,vals]))>=len(packed(a)):
            out.extend([None,a])
        else:out.extend([pos,vals])
    return out

def selftest():
    a=[[1,2,3],[5,5,6],[7,7,8],[0,1,0],[0,0,0],[0,0,0],[0,0,0],[1,1,1],[2,2,2]]
    b=[[3,1,4,2],[6,5,8,5],[8,9,10,7],[0,1,0,1],[0,0,0,0],[0,0,0,0],[0,0,0,0],[1,1,2,1],[2,2,3,2]]
    for target in (a,b):
        mp=align(a[0],target[0],a[1],target[1])
        p=patch(a,target,mp)
        assert restore_py(a,mp,len(target[0]),p)==target
    assert patch(a,a,None)==[[] for _ in range(18)]
    print("MENU_SELF_TEST OK",flush=True)

def build(pg,compression):
    assert compression in ("pglz","lz4")
    selftest()
    # A base contains a real store's complete normalized menu, not an extra copy.
    # Similar stores keep only its ID, optional ordering map and field overrides.
    basecols=",".join(f"{f} {t}[] COMPRESSION {compression} NOT NULL" for f,t in zip(FIELDS,TYPES))
    patchcols=",".join(f"{f}_pos integer[] COMPRESSION {compression},{f}_val {t}[] COMPRESSION {compression} NOT NULL" for f,t in zip(FIELDS,TYPES))
    pg.execute(f"""CREATE TABLE frt_field.menu_template(generation text NOT NULL,store_id integer NOT NULL,{basecols},
       PRIMARY KEY(generation,store_id)) WITH(toast_tuple_target=512);
       CREATE TABLE frt_field.store_menu(generation text NOT NULL,store_id integer NOT NULL,base_id integer NOT NULL,
       mapping integer[] COMPRESSION {compression},{patchcols},PRIMARY KEY(generation,store_id)) WITH(toast_tuple_target=512)""")
    bases={};exact_order={};exact_set={};buckets=collections.defaultdict(collections.deque)
    stats=collections.Counter()
    counts=collections.Counter()
    base_file=pathlib.Path("menu-base.jsonl");delta_file=pathlib.Path("menu-delta.jsonl")
    with base_file.open("w") as bf,delta_file.open("w") as df,pg.transaction():
        with pg.cursor(name="menu_input") as cur:
            cur.itersize=128
            cur.execute("SELECT * FROM frt_field.store_product ORDER BY store_id")
            for row in cur:
                sid=row["store_id"];g=row["generation"];a=[row[f] for f in FIELDS];n=len(a[0])
                assert n and all(len(v)==n for v in a)
                pairs=list(zip(a[0],a[1]))
                order_key=fingerprint(pairs);set_key=fingerprint(sorted(pairs))
                sigs=signatures(set(a[0]))
                hits=[]
                if order_key in exact_order:hits.append((exact_order[order_key],"ordered"))
                if set_key in exact_set:hits.append((exact_set[set_key],"reordered"))
                candidates=collections.Counter(i for j,k in enumerate(sigs) for i in buckets[(j,k)])
                used={i for i,_ in hits}
                names=set(a[0])
                rank=[]
                for i,_ in candidates.most_common(8):
                    if i in used:continue
                    b=json.loads(zlib.decompress(bases[i]))
                    bn=set(b[0]);overlap=len(bn&names)
                    if overlap and overlap/max(len(names),len(bn))>=.60:
                        rank.append((overlap/max(len(names),len(bn)),i))
                hits.extend((i,"similar") for _,i in sorted(rank,reverse=True)[:2])
                original=packed(a);best=None;cost=len(original)
                tested=set()
                for i,kind in hits:
                    if i in tested:continue
                    tested.add(i)
                    b=json.loads(zlib.decompress(bases[i]))
                    mp=align(b[0],a[0],b[1],a[1])
                    if mp is None and len(b[0])!=n:continue
                    p=patch(b,a,mp)
                    estimate=len(packed([mp,p]))+16
                    if estimate<cost:
                        assert restore_py(b,mp,n,p)==a
                        best=(i,kind,mp,p);cost=estimate
                if best is None:
                    bf.write(json.dumps([g,sid,*a],separators=(",",":"))+"\n")
                    bases[sid]=original
                    exact_order.setdefault(order_key,sid)
                    exact_set.setdefault(set_key,sid)
                    for j,k in enumerate(sigs):
                        q=buckets[(j,k)];q.append(sid)
                        if len(q)>64:q.popleft()
                    stats["template_stores"]+=1;stats["template_products"]+=n
                else:
                    i,kind,mp,p=best
                    df.write(json.dumps([g,sid,i,mp,*p],separators=(",",":"))+"\n")
                    stats["shared_stores"]+=1;stats["shared_products"]+=n
                    stats[kind+"_stores"]+=1;stats[kind+"_products"]+=n
                    stats["estimated_encoded_bytes_saved"]+=len(original)-cost
                    for j,f in enumerate(FIELDS):
                        pos,val=p[2*j:2*j+2]
                        if pos==[]:counts[f+"_fully_inherited_stores"]+=1
                        elif pos is None:counts[f+"_full_override_values"]+=len(val)
                        else:counts[f+"_sparse_override_values"]+=len(val)
                    if mp is not None:stats["mapped_stores"]+=1
                stats["stores"]+=1;stats["products"]+=n
                if stats["stores"]%5000==0:print("MENU_PROGRESS",dict(stats),flush=True)
    for path,table in ((base_file,"menu_template"),(delta_file,"store_menu")):
        with path.open() as f,pg.cursor() as cur,cur.copy("COPY frt_field."+table+" FROM STDIN") as cp:
            for line in f:cp.write_row(json.loads(line))
        path.unlink()
    pg.execute("""CREATE FUNCTION frt_field.restore_menu(b anyarray,mp integer[],pos integer[],v anyarray)
      RETURNS anyarray LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
      DECLARE result b%TYPE; i int;
      BEGIN
        IF pos IS NULL THEN RETURN v;END IF;
        IF mp IS NULL AND cardinality(pos)=0 THEN RETURN b;END IF;
        IF mp IS NULL THEN result:=b;
        ELSE result:=ARRAY(SELECT b[u.x] FROM unnest(mp) WITH ORDINALITY u(x,ord) ORDER BY u.ord);END IF;
        IF cardinality(pos)=0 THEN RETURN result;END IF;
        IF cardinality(pos)<=16 THEN
          FOR i IN 1..cardinality(pos) LOOP result[pos[i]]:=v[i];END LOOP;
          RETURN result;
        END IF;
        RETURN ARRAY(SELECT CASE WHEN p.i IS NOT NULL THEN p.val ELSE q.val END
          FROM unnest(result) WITH ORDINALITY q(val,ord)
          LEFT JOIN unnest(pos,v) p(i,val) ON p.i=q.ord ORDER BY q.ord);
      END $$""")
    fields=",".join(FIELDS)
    delta=",".join(f"frt_field.restore_menu(b.{f},d.mapping,d.{f}_pos,d.{f}_val) AS {f}" for f in FIELDS)
    pg.execute(f"""CREATE VIEW frt_field.reconstructed_menu AS
        SELECT generation,store_id,{fields} FROM frt_field.menu_template
        UNION ALL SELECT d.generation,d.store_id,{delta} FROM frt_field.store_menu d
        JOIN frt_field.menu_template b ON b.generation=d.generation AND b.store_id=d.base_id""")
    pg.execute("ANALYZE frt_field.menu_template; ANALYZE frt_field.store_menu")
    # Verify all nine normalized fields, including every shop's original ordinal.
    cond=" OR ".join(f"a.{f} IS DISTINCT FROM b.{f}" for f in FIELDS)
    pg.execute("SET statement_timeout='8min'")
    try:
        bad=pg.execute(f"""SELECT count(*) n FROM frt_field.store_product a
            FULL JOIN frt_field.reconstructed_menu b USING(generation,store_id)
            WHERE a.store_id IS NULL OR b.store_id IS NULL OR {cond}""").fetchone()["n"]
    finally:pg.execute("SET statement_timeout=0")
    assert bad==0,("menu roundtrip",bad)
    assert pg.execute("SELECT sum(cardinality(product_ids)) n FROM frt_field.reconstructed_menu").fetchone()["n"]==stats["products"]
    pg.execute("DROP TABLE frt_field.store_product")
    pg.execute("CREATE VIEW frt_field.store_product AS SELECT * FROM frt_field.reconstructed_menu")
    result=dict(stats);result["field_inheritance"]=dict(counts);result["mismatched_stores"]=bad
    result["compression"]=compression
    print("MENU_TEMPLATE_REPORT",json.dumps(result),flush=True)
    return result
