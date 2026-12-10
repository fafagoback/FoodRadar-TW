"""SQL-only reader optimization for the existing lossless normalized artifact.
No persistent cache, duplicate search table, or change to normalized physical data.
"""
import re
from experiment_field_normalization import FLOAT_FIELDS, ROOT

FIELDS=("product_ids","category_ids","price_ids","flags","discount_pct","savings","verified_pct","seen_ids","first_ids")
TYPES=("integer",)+("smallint",)*8

def install(pg):
    pg.execute("""CREATE FUNCTION frt_field.pick_menu(b anyarray,mp integer[],pos integer[],v anyarray,j integer)
      RETURNS anyelement LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
      DECLARE ix int;
      BEGIN
        IF pos IS NULL THEN RETURN v[j];END IF;
        IF cardinality(pos)>0 THEN
          ix:=array_position(pos,j);
          IF ix IS NOT NULL THEN RETURN v[ix];END IF;
        END IF;
        RETURN b[CASE WHEN mp IS NULL THEN j ELSE mp[j] END];
      END $$""")
    names=["product_id","category_id","price_id","flags","discount_code","savings_code","verified_code","seen_id","first_id"]
    signature=",".join(n+" "+t for n,t in zip(names,TYPES))
    base=",".join(f"b.{f}[j]" for f in FIELDS)
    delta=",".join(f"frt_field.pick_menu(b.{f},d.mapping,d.{f}_pos,d.{f}_val,j)" for f in FIELDS)
    pg.execute(f"""CREATE FUNCTION frt_field.menu_point(g text,sid integer,j integer)
      RETURNS TABLE({signature}) LANGUAGE sql STABLE PARALLEL SAFE AS $$
        SELECT {base} FROM frt_field.menu_template b WHERE b.generation=g AND b.store_id=sid AND j BETWEEN 1 AND cardinality(b.product_ids)
        UNION ALL SELECT {delta} FROM frt_field.store_menu d
        JOIN frt_field.menu_template b ON b.generation=d.generation AND b.store_id=d.base_id
        WHERE d.generation=g AND d.store_id=sid
          AND j BETWEEN 1 AND CASE WHEN d.mapping IS NULL THEN cardinality(b.product_ids) ELSE cardinality(d.mapping) END
      $$""")
    pg.execute("""CREATE FUNCTION frt_field.item_point(g text,sid integer,j integer)
      RETURNS TABLE(name_id integer,description_id integer,category_id integer,price_id integer,flags smallint,
                    discount_pct double precision,savings double precision,verified_pct double precision,seen_id integer,first_id integer)
      LANGUAGE sql STABLE PARALLEL SAFE AS $$
      SELECT p.name_ids[(m.product_id-1)%2048+1],p.description_ids[(m.product_id-1)%2048+1]::integer,
       m.category_id::integer,m.price_id::integer,m.flags,n.discount_pct[m.discount_code],n.savings[m.savings_code],
       n.verified_pct[m.verified_code],m.seen_id::integer,m.first_id::integer
      FROM frt_field.menu_point(g,sid,j) m JOIN frt_field.product_segment p ON p.segment=(m.product_id-1)/2048
      CROSS JOIN frt_field.number_dictionary n $$""")
    pg.execute("""CREATE FUNCTION frt_field.menu_length(g text,sid integer) RETURNS integer
      LANGUAGE sql STABLE PARALLEL SAFE AS $$
      SELECT cardinality(b.product_ids) FROM frt_field.menu_template b WHERE b.generation=g AND b.store_id=sid
      UNION ALL SELECT CASE WHEN d.mapping IS NULL THEN cardinality(b.product_ids) ELSE cardinality(d.mapping) END
      FROM frt_field.store_menu d JOIN frt_field.menu_template b ON b.generation=d.generation AND b.store_id=d.base_id
      WHERE d.generation=g AND d.store_id=sid $$""")
    # The original source and normalized arrays have identical row ordinals.
    # Validate scalar picking for deterministic sample plus boundaries.
    bad=pg.execute("""WITH chosen AS MATERIALIZED (
        SELECT generation,store_id,product_ids FROM frt_field.store_product
        WHERE store_id%97=0
      ), sampled AS (
        SELECT s.generation,s.store_id,j FROM chosen s CROSS JOIN LATERAL
        unnest(ARRAY[1,greatest(1,cardinality(s.product_ids)/2),cardinality(s.product_ids)]) j
      )
      SELECT count(*) n FROM sampled q
      JOIN frt_field.search_view a USING(generation,store_id)
      LEFT JOIN LATERAL frt_field.item_point(q.generation,q.store_id,q.j) p ON true
      WHERE p.name_id IS DISTINCT FROM a.name_ids[q.j]
      OR p.category_id IS DISTINCT FROM a.category_ids[q.j]
      OR p.price_id IS DISTINCT FROM a.price_ids[q.j]
      OR p.flags IS DISTINCT FROM a.flags[q.j]
      OR p.discount_pct IS DISTINCT FROM a.discount_pct[q.j]
      OR p.savings IS DISTINCT FROM a.savings[q.j]
      OR p.verified_pct IS DISTINCT FROM a.verified_pct[q.j]
      OR p.seen_id IS DISTINCT FROM a.seen_ids[q.j]
      OR p.first_id IS DISTINCT FROM a.first_ids[q.j]""").fetchone()["n"]
    assert bad==0,("point reader parity",bad)
    print("POINT_READER_PARITY OK",flush=True)

def reader_sql():
    reader=(ROOT/"sql-native-reader.sql").read_text()
    reader=reader.replace('frt_catalog."FRT_search_store"%ROWTYPE',"record")
    old='SELECT * INTO STRICT s FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;'
    assert reader.count(old)==2
    reader=reader.replace(old,"SELECT * INTO STRICT s FROM frt_field.item_point(g,id0,j);")
    reader=reader.replace("IF ord0<0 OR j>cardinality(s.name_ids) THEN","IF ord0<0 THEN")
    mapping={"name_ids":"name_id","category_ids":"category_id","price_ids":"price_id","flags":"flags",
             "discount_pct":"discount_pct","savings":"savings","verified_pct":"verified_pct","seen_ids":"seen_id","first_ids":"first_id"}
    for k,v in mapping.items():reader=reader.replace("s."+k+"[j]","s."+v)
    old='SELECT cardinality(x.name_ids) INTO n FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;'
    assert reader.count(old)==1
    reader=reader.replace(old,"SELECT frt_field.menu_length(g,id0) INTO n;")
    assert 'frt_catalog."FRT_search_store"' not in reader
    reader=reader.replace('frt_catalog."FRT_relational_prices"',"frt_field.price_view")
    reader=reader.replace('frt_catalog."FRT_shop_chunks"',"frt_field.shop").replace('frt_catalog."FRT_dictionary"',"frt_field.dictionary")
    reader,n=re.subn(r"desc0:=CASE WHEN dr=-1 THEN NULL WHEN dr=-2 THEN '' WHEN dr>=0 THEN .*? END;",
      "SELECT d.value INTO STRICT desc0 FROM frt_field.description d WHERE d.id=s.description_id;",reader)
    assert n==1
    return reader

def search_sql():
    search=(ROOT/"search.sql").read_text()
    # Materialize scope before decoding any templates, once per relevant store.
    old='JOIN frt_catalog."FRT_search_store" s ON s.generation=g AND s.store_id=sc.store_id'
    assert search.count(old)==1
    search=search.replace(old,"JOIN frt_field.store_product s ON s.generation=g AND s.store_id=sc.store_id")
    # Expand dictionaries once rather than subscripting a toasted array for
    # every product. Preserve exact numeric values and ordinal.
    old="), scoped_stores AS MATERIALIZED ("
    assert search.count(old)==1
    defs=[]
    for k in FLOAT_FIELDS:
        defs.append(f"""{k}_dict AS MATERIALIZED (SELECT v.id::smallint id,v.val
          FROM frt_field.number_dictionary n CROSS JOIN LATERAL unnest(n.{k}) WITH ORDINALITY v(val,id))""")
    defs.append("""products_dict AS MATERIALIZED (
      SELECT (p.segment*2048+v.ord)::integer id,v.name_id
      FROM frt_field.product_segment p CROSS JOIN opt x
      CROSS JOIN LATERAL unnest(p.name_ids) WITH ORDINALITY v(name_id,ord)
      WHERE x.need_names)""")
    search=search.replace(old,"), "+",\n".join(defs)+", scoped_stores AS MATERIALIZED (")
    old="SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,u.*"
    assert search.count(old)==1
    search=search.replace(old,"""SELECT s.store_id,s.outside_radius,s.city,s.search_norm,s.rating,s.name_rank,
        p.name_id,u.category_id,u.price_id,u.flags,dp.val AS discount_pct,sv.val AS savings,
        vp.val AS verified_pct,u.seen_id,u.first_id,u.ord""")
    old="""CROSS JOIN LATERAL unnest(s.name_ids,s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(name_id,category_id,price_id,flags,discount_pct,savings,verified_pct,seen_id,first_id,ord)"""
    assert search.count(old)==1
    search=search.replace(old,"""CROSS JOIN LATERAL unnest(s.product_ids,s.category_ids,s.price_ids,s.flags,s.discount_pct,s.savings,s.verified_pct,s.seen_ids,s.first_ids)
 WITH ORDINALITY u(product_id,category_id,price_id,flags,discount_code,savings_code,verified_code,seen_id,first_id,ord)
 LEFT JOIN products_dict p ON p.id=u.product_id
 LEFT JOIN discount_pct_dict dp ON dp.id=u.discount_code
 LEFT JOIN savings_dict sv ON sv.id=u.savings_code
 LEFT JOIN verified_pct_dict vp ON vp.id=u.verified_code""")
    start=search.index("), expanded AS MATERIALIZED (")
    end=search.index("), names AS MATERIALIZED",start)
    section=search[start:end].replace("u.discount_pct>=","dp.val>=").replace("u.savings>=","sv.val>=")
    search=search[:start]+section+search[end:]
    return search.replace('frt_catalog."FRT_relational_prices"',"frt_field.price_view")
