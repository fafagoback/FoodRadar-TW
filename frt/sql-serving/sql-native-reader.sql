-- Experimental native SQL reader; private functions only. Do not deploy until full parity.
CREATE OR REPLACE FUNCTION frt_native_codec.int_node(v bigint) RETURNS bytea
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$ SELECT decode('a6','hex')||int8send(v) $$;
CREATE OR REPLACE FUNCTION frt_native_codec.i(b bytea,ord int) RETURNS int
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$ SELECT frt_native_codec.num(frt_native_codec.at(b,ord))::int $$;
CREATE OR REPLACE FUNCTION frt_native_codec.b(b bytea) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
BEGIN IF get_byte(b,0)<>169 THEN RAISE EXCEPTION 'expected bytes';END IF;RETURN substring(b from 2);END $$;
CREATE OR REPLACE FUNCTION frt_native_codec.t(b bytea) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
BEGIN IF get_byte(b,0)=160 THEN RETURN NULL;ELSIF get_byte(b,0)=168 THEN RETURN convert_from(substring(b from 2),'UTF8');ELSE RETURN frt_native_codec.j(b)#>>'{}';END IF;END $$;
CREATE OR REPLACE FUNCTION frt_native_codec.map_at(b bytea,k text) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE i int; n int:=frt_native_codec.n(b);
BEGIN FOR i IN 0..n/2-1 LOOP
 IF frt_native_codec.t(frt_native_codec.at(b,i*2))=k THEN RETURN frt_native_codec.at(b,i*2+1);END IF;
 END LOOP;RETURN NULL;END $$;
CREATE OR REPLACE FUNCTION frt_native_codec.find_int(b bytea,k int,rows boolean DEFAULT false) RETURNS int
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE lo int:=0;hi int:=frt_native_codec.n(b)-1;mid int;v int;node bytea;
BEGIN WHILE lo<=hi LOOP
 mid:=(lo+hi)/2;node:=frt_native_codec.at(b,mid);
 IF rows THEN node:=frt_native_codec.at(node,0);END IF;
 v:=frt_native_codec.num(node)::int;
 IF v=k THEN RETURN mid;ELSIF v<k THEN lo:=mid+1;ELSE hi:=mid-1;END IF;
 END LOOP;RETURN -1;END $$;
CREATE OR REPLACE FUNCTION frt_native_codec.col_at(c bytea,ord int) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE k int:=frt_native_codec.i(c,0);p bytea:=frt_native_codec.at(c,1);v bytea;i int;
BEGIN
 IF ord<0 THEN RAISE EXCEPTION 'negative column ordinal';END IF;
 CASE k
 WHEN 0 THEN RETURN frt_native_codec.at(p,ord);
 WHEN 1 THEN RETURN p;
 WHEN 3 THEN RETURN frt_native_codec.int_node((get_byte(frt_native_codec.b(p),ord/8)>>(ord%8))&1);
 WHEN 5 THEN RETURN frt_native_codec.int_node(get_byte(frt_native_codec.b(p),ord));
 WHEN 6 THEN
  i:=frt_native_codec.find_int(frt_native_codec.at(p,1),ord);
  RETURN CASE WHEN i<0 THEN frt_native_codec.at(p,0) ELSE frt_native_codec.path(p,ARRAY[2,i]) END;
 ELSE RAISE EXCEPTION 'unconverted column encoding %',k;END CASE;
END $$;
CREATE OR REPLACE FUNCTION frt_native_codec.num_dec(v jsonb) RETURNS float8
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN v IS NULL OR v='null'::jsonb THEN NULL WHEN jsonb_typeof(v)='array' THEN (v->>0)::float8 ELSE (v#>>'{}')::float8/100 END
$$;
CREATE OR REPLACE FUNCTION frt_native_codec.decompact_float(v jsonb) RETURNS float8
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN v IS NULL OR v='null'::jsonb THEN NULL WHEN jsonb_typeof(v)='array' THEN (v->>0)::float8 WHEN (v#>>'{}')::float8>=0 THEN (v#>>'{}')::float8 ELSE -(v#>>'{}')::float8/100 END
$$;
CREATE OR REPLACE FUNCTION frt_native_codec.decompact_cents(v jsonb) RETURNS bigint
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN v IS NULL OR v='null'::jsonb THEN NULL WHEN jsonb_typeof(v)='array' THEN floor((v->>0)::float8*100+0.5)::bigint WHEN (v#>>'{}')::float8>=0 THEN ((v#>>'{}')::float8*100)::bigint ELSE -(v#>>'{}')::bigint END
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_dict(g text,k text) RETURNS bytea
LANGUAGE sql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
 SELECT string_agg(x.payload,decode('','hex') ORDER BY x.key) FROM frt_catalog."FRT_dictionary" x
 WHERE x.generation=g AND (x.key=k OR (x.key>=k||':part:' AND x.key<k||':part;'))
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_index(g text,k text) RETURNS bytea
LANGUAGE sql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
 SELECT string_agg(x.payload,decode('','hex') ORDER BY x.key) FROM frt_catalog."FRT_relational_frontend_index" x
 WHERE x.generation=g AND (x.key=k OR (x.key>=k||':part:' AND x.key<k||':part;'))
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_shop(g text,cid int) RETURNS bytea
LANGUAGE sql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
 SELECT string_agg(x.payload,decode('','hex') ORDER BY x.id) FROM frt_catalog."FRT_shop_chunks" x
 WHERE x.generation=g AND x.id>=cid*1024 AND x.id<cid*1024+1024
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_hist_chunk(g text,cid int) RETURNS bytea
LANGUAGE sql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
 SELECT string_agg(x.payload,decode('','hex') ORDER BY x.id) FROM frt_catalog."FRT_history_chunks" x
 WHERE x.generation=g AND x.id>=cid*1024 AND x.id<cid*1024+1024
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_header(g text,id0 int) RETURNS jsonb
LANGUAGE sql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
 SELECT frt_native_codec.j(frt_native_codec.at(frt_catalog.native_index(g,'h:'||(id0/256)::text),id0%256))
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_token(tokens bytea,k text,id0 int) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN id0>=0 THEN frt_native_codec.t(frt_native_codec.at(frt_native_codec.map_at(tokens,k),id0)) END
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_text(g text,k text,id0 int) RETURNS text
LANGUAGE sql STABLE SET search_path=pg_catalog,frt_catalog AS $$
 SELECT CASE WHEN id0>=0 THEN frt_native_codec.t(frt_native_codec.at(frt_catalog.native_dict(g,k||':'||CASE WHEN k='shared_descs' THEN (id0/2048)::text ELSE lpad((id0/2048)::text,6,'0') END),id0%2048)) END
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_latest(g text) RETURNS text
LANGUAGE sql STABLE SET search_path=pg_catalog,frt_catalog AS $$
 SELECT max((x->>1) COLLATE "C") FROM jsonb_array_elements(frt_native_codec.j(frt_catalog.native_dict(g,'__crawl_batches'))) x WHERE coalesce(x->>1,'')<>''
$$;
CREATE OR REPLACE FUNCTION frt_native_codec.uuid_at(raw bytea,i int) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
BEGIN
 IF i<0 OR (i+1)::bigint*16>length(raw) THEN RAISE EXCEPTION 'UUID index out of range';END IF;
 RETURN (encode(substring(raw from 1+i*16 for 16),'hex')::uuid)::text;
END $$;
CREATE OR REPLACE FUNCTION frt_catalog.native_ref_uuid(g text,chunk bytea,ref int) RETURNS text
LANGUAGE plpgsql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
DECLARE rep bytea:=frt_native_codec.b(frt_native_codec.at(chunk,1));nr int:=length(rep)/16;raw bytea;i int;
BEGIN
 IF ref<nr THEN RETURN frt_native_codec.uuid_at(rep,ref);END IF;
 i:=ref-nr;
 SELECT payload INTO STRICT raw FROM frt_catalog."FRT_uuid_chunks" x WHERE x.generation=g AND x.id=i/2048+1;
 RETURN frt_native_codec.uuid_at(raw,i%2048);
END $$;
CREATE OR REPLACE FUNCTION frt_catalog.native_local_uuid(g text,chunk bytea,cols bytea,i int) RETURNS text
LANGUAGE sql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
 SELECT frt_catalog.native_ref_uuid(g,chunk,frt_native_codec.num(frt_native_codec.col_at(frt_native_codec.at(cols,2),i))::int)
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_product_uuid(g text,chunk bytea,rec bytea,ord int) RETURNS text
LANGUAGE plpgsql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $$
DECLARE bits bytea:=frt_native_codec.b(frt_native_codec.path(rec,ARRAY[1,0]));rank int;ref int;
BEGIN
 rank:=bit_count(substring(bits from 1 for ord/8))::int+bit_count(((get_byte(bits,ord/8)&((1<<(ord%8))-1))::bit(8)))::int;
 IF (get_byte(bits,ord/8)&(1<<(ord%8)))<>0 THEN
  RETURN frt_native_codec.uuid_at(frt_native_codec.b(frt_native_codec.at(chunk,0)),frt_native_codec.i(rec,2)+rank);
 END IF;
 ref:=frt_native_codec.num(frt_native_codec.path(rec,ARRAY[1,1,ord-rank]))::int;
 RETURN frt_catalog.native_ref_uuid(g,chunk,ref);
END $$;
CREATE OR REPLACE FUNCTION frt_catalog.native_short_url(v text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $$
 SELECT CASE WHEN v='' THEN '' WHEN left(v,1)='!' THEN substring(v from 2) ELSE 'https://www.ubereats.com/tw/store/'||v END
$$;

-- Return the exact existing productCard plus the unrounded source price for history.
CREATE OR REPLACE FUNCTION frt_catalog.native_item(g text,id0 int,ord0 int,tokens bytea,latest text) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE
 st frt_catalog."FRT_relational_stores"%ROWTYPE; s frt_catalog."FRT_search_store"%ROWTYPE; pr frt_catalog."FRT_relational_prices"%ROWTYPE;
 h jsonb; sm jsonb; chunk bytea; rec bytea; cols bytea; c jsonb[]; cw jsonb; sec jsonb; row0 jsonb; v jsonb;
 j int:=ord0+1; i int; bf int; av int; so int; dr int; puid text; suid text; desc0 text;
 store_first text;store_last text;first0 text;listed text;last0 text;ev text;ptype text;mq_ptype text;url0 text;store_url text;
 price0 float8;mq_price float8;mq_eff float8;eff float8;qty int;mq_qty int;ref0 float8;sd_ref float8;sd_pct float8;sd_amt float8;vd_pct float8;
 raw float8;verified float8;effective float8;refprice float8;pct float8;
 native boolean;cur boolean;present boolean;drop0 boolean;has_vprice boolean;
BEGIN
 SELECT * INTO STRICT st FROM frt_catalog."FRT_relational_stores" x WHERE x.generation=g AND x.id=id0;
 SELECT * INTO STRICT s FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;
 IF ord0<0 OR j>cardinality(s.name_ids) THEN RAISE EXCEPTION 'invalid product ordinal';END IF;
 SELECT * INTO STRICT pr FROM frt_catalog."FRT_relational_prices" x WHERE x.generation=g AND x.id=s.price_ids[j];
 h:=frt_catalog.native_header(g,id0);
 IF h IS NULL OR (h->>0)::int<>id0 THEN RAISE EXCEPTION 'missing store header';END IF;
 chunk:=frt_catalog.native_shop(g,(h->>6)::int);
 rec:=frt_native_codec.path(chunk,ARRAY[3,(h->>7)::int]);
 sm:=frt_native_codec.j(frt_native_codec.at(rec,0));cols:=frt_native_codec.at(rec,1);
 IF cols IS NULL THEN RAISE EXCEPTION 'missing compact store record';END IF;
 SELECT array_agg(CASE WHEN x IN(0,38) THEN NULL::jsonb ELSE frt_native_codec.j(frt_native_codec.col_at(frt_native_codec.at(cols,x+2),ord0)) END ORDER BY x)
 INTO c FROM generate_series(0,41) x;
 bf:=(c[17]#>>'{}')::int;
 cw:=CASE WHEN coalesce(c[42]#>>'{}','')='' THEN '{}'::jsonb ELSE (c[42]#>>'{}')::jsonb END;
 IF jsonb_typeof(cw) IS DISTINCT FROM 'object' THEN RAISE EXCEPTION 'invalid catalog extra';END IF;
 av:=(bf>>6)&3;so:=(bf>>8)&3;
 IF av<>0 THEN cw:=cw||jsonb_build_object('is_available',CASE av WHEN 1 THEN true WHEN 2 THEN false END);END IF;
 IF so<>0 THEN cw:=cw||jsonb_build_object('is_sold_out',CASE so WHEN 1 THEN true WHEN 2 THEN false END);END IF;
 IF c[33]<>'-1'::jsonb THEN cw:=cw||jsonb_build_object('display_original_price_cents',CASE WHEN c[33]='-2'::jsonb THEN NULL ELSE frt_native_codec.decompact_cents(c[33]->0) END);END IF;
 IF c[34]<>'-1'::jsonb THEN cw:=cw||jsonb_build_object('native_promo_type',CASE WHEN c[34]='-2'::jsonb THEN NULL ELSE frt_catalog.native_token(tokens,'npromo',(c[34]#>>'{}')::int) END);END IF;
 IF c[35]<>'-1'::jsonb THEN cw:=cw||jsonb_build_object('availability_state',CASE WHEN c[35]='-2'::jsonb THEN NULL ELSE frt_catalog.native_token(tokens,'avail',(c[35]#>>'{}')::int) END);END IF;
 IF c[36]<>'-1'::jsonb THEN cw:=cw||jsonb_build_object('cart_promo_label',CASE WHEN c[36]='-2'::jsonb THEN NULL ELSE frt_catalog.native_token(tokens,'clabel',(c[36]#>>'{}')::int) END);END IF;
 IF c[37]<>'-1'::jsonb THEN cw:=cw||jsonb_build_object('promotion_uuid',CASE WHEN c[37]='-2'::jsonb THEN NULL ELSE frt_catalog.native_local_uuid(g,chunk,cols,(c[37]#>>'{}')::int) END);END IF;
 IF c[38]<>'-1'::jsonb THEN cw:=cw||jsonb_build_object('cart_campaign_uuid',CASE WHEN c[38]='-2'::jsonb THEN NULL ELSE frt_catalog.native_local_uuid(g,chunk,cols,(c[38]#>>'{}')::int) END);END IF;
 sec:=frt_native_codec.j(frt_native_codec.path(cols,ARRAY[40,(c[40]#>>'{}')::int]));
 IF sec<>'-1'::jsonb THEN
  IF sec='-2'::jsonb THEN cw:=cw||jsonb_build_object('section_uuids',NULL);
  ELSIF jsonb_typeof(sec)='number' THEN cw:=cw||jsonb_build_object('section_uuids',jsonb_build_array(frt_catalog.native_local_uuid(g,chunk,cols,(sec#>>'{}')::int)));
  ELSE SELECT coalesce(jsonb_agg(frt_catalog.native_local_uuid(g,chunk,cols,(q.v#>>'{}')::int) ORDER BY q.i),'[]'::jsonb) INTO v FROM jsonb_array_elements(sec) WITH ORDINALITY q(v,i);
   cw:=cw||jsonb_build_object('section_uuids',v);
  END IF;
 END IF;
 dr:=(c[2]#>>'{}')::int;
 desc0:=CASE WHEN dr=-1 THEN NULL WHEN dr=-2 THEN '' WHEN dr>=0 THEN frt_catalog.native_text(g,'shared_descs',dr) ELSE frt_native_codec.t(frt_native_codec.path(chunk,ARRAY[2,-dr-3])) END;
 puid:=CASE WHEN length(frt_native_codec.b(frt_native_codec.at(chunk,0)))=0 AND length(frt_native_codec.b(frt_native_codec.at(chunk,1)))=0 THEN id0::text||':'||ord0::text ELSE frt_catalog.native_product_uuid(g,chunk,rec,ord0) END;suid:=(encode(st.uuid,'hex')::uuid)::text;
 has_vprice:=(s.flags[j]&128)<>0 AND pr.effective_cents>0;
 price0:=CASE WHEN c[3]='0'::jsonb THEN pr.original_cents::float8/100 ELSE frt_native_codec.decompact_float(c[3]->0) END;
 mq_price:=CASE WHEN c[4]='0'::jsonb THEN price0 ELSE frt_native_codec.decompact_float(c[4]->0) END;
 mq_eff:=CASE WHEN c[5]='0'::jsonb THEN CASE WHEN has_vprice THEN pr.effective_cents::float8/100 END ELSE frt_native_codec.decompact_float(c[5]->0) END;
 eff:=CASE WHEN c[6]='0'::jsonb THEN price0 WHEN c[6]='-1'::jsonb THEN NULL WHEN c[6]='1'::jsonb THEN mq_eff ELSE frt_native_codec.decompact_float(c[6]->0) END;
 qty:=CASE WHEN c[7]='0'::jsonb THEN pr.quantity ELSE (c[7]->>0)::int END;
 mq_qty:=CASE WHEN c[8]='0'::jsonb THEN CASE WHEN has_vprice THEN pr.quantity END ELSE (c[8]->>0)::int END;
 ptype:=CASE WHEN c[9]='0'::jsonb THEN pr.promotion ELSE frt_catalog.native_token(tokens,'ptype',(c[9]->>0)::int) END;
 mq_ptype:=CASE WHEN c[10]='0'::jsonb THEN ptype ELSE frt_catalog.native_token(tokens,'ptype',(c[10]->>0)::int) END;
 store_url:=h->>5;
 url0:=CASE WHEN c[11]='null'::jsonb THEN store_url WHEN jsonb_typeof(c[11])='array' THEN NULL ELSE frt_catalog.native_short_url(c[11]#>>'{}') END;
 first0:=CASE WHEN c[12]='0'::jsonb THEN coalesce(frt_catalog.native_token(tokens,'ts',s.seen_ids[j]),'') ELSE frt_catalog.native_token(tokens,'ts',(c[12]->>0)::int) END;
 listed:=CASE WHEN c[13]='0'::jsonb THEN coalesce(frt_catalog.native_token(tokens,'ts',s.seen_ids[j]),'') ELSE frt_catalog.native_token(tokens,'ts',(c[13]->>0)::int) END;
 last0:=frt_catalog.native_token(tokens,'ts',(c[14]#>>'{}')::int);
 store_first:=frt_catalog.native_token(tokens,'ts',(sm->>0)::int);store_last:=frt_catalog.native_token(tokens,'ts',(sm->>1)::int);
 ref0:=CASE WHEN c[19]='-99'::jsonb THEN price0 ELSE frt_native_codec.decompact_float(c[19]) END;
 sd_ref:=CASE WHEN c[20]='-99'::jsonb THEN ref0 WHEN c[20]='-98'::jsonb THEN price0 ELSE frt_native_codec.decompact_float(c[20]) END;
 sd_pct:=CASE WHEN c[21]='0'::jsonb THEN frt_catalog.sparse_val(s.disc_ords,s.disc_vals,ord0) ELSE frt_native_codec.num_dec(c[21]->0) END;
 sd_amt:=CASE WHEN c[22]='0'::jsonb THEN frt_catalog.sparse_val(s.disc_ords,s.sav_vals,ord0) ELSE frt_native_codec.num_dec(c[22]->0) END;
 ev:=frt_catalog.native_token(tokens,'ev',(c[18]#>>'{}')::int);
 vd_pct:=CASE WHEN c[32]<>'0'::jsonb THEN frt_native_codec.num_dec(c[32]->0)
  WHEN ev IS DISTINCT FROM 'VERIFIED_MENU' THEN 0
  WHEN coalesce((cw->>'display_original_price_cents')::float8,0)>0 AND mq_eff>0 THEN (((cw->>'display_original_price_cents')::float8/100-mq_eff)*100)/((cw->>'display_original_price_cents')::float8/100)
  WHEN price0>0 AND eff>0 AND eff<price0 THEN (price0-eff)*100/price0 ELSE 0 END;
 native:=coalesce(ev='VERIFIED_MENU',false);
 raw:=coalesce(nullif(mq_price,0),price0,0);verified:=CASE WHEN native THEN coalesce(mq_eff,0) ELSE 0 END;
 effective:=CASE WHEN verified>0 THEN verified ELSE raw END;
 cur:=coalesce(store_last=latest AND last0=latest AND (sm->>2)::int=1 AND ((bf>>1)&1)=1 AND native,false);
 present:=cur AND ((bf>>2)&1)=1 AND cw->'is_sold_out' IS DISTINCT FROM 'true'::jsonb AND cw->'is_available' IS DISTINCT FROM 'false'::jsonb AND coalesce(price0,0)>0;
 refprice:=coalesce(sd_ref,0);pct:=CASE WHEN cur THEN coalesce(sd_pct,0) ELSE 0 END;
 drop0:=cur AND pct>0 AND refprice>effective;
 row0:=jsonb_build_object(
  'product_id',puid,'product_uuid',puid,'store_id',suid,'store_uuid',suid,
  'store_name',st.name,'product_name',frt_catalog.native_text(g,'product_name',s.name_ids[j]),'category_name',frt_catalog.native_text(g,'category',s.category_ids[j]),'description',desc0,
  'display_original_price',CASE WHEN jsonb_typeof(cw->'display_original_price_cents')='number' AND (cw->>'display_original_price_cents')::numeric=trunc((cw->>'display_original_price_cents')::numeric) THEN (cw->>'display_original_price_cents')::float8/100 END,
  'category_uuids',CASE WHEN jsonb_typeof(cw->'section_uuids')='array' THEN cw->'section_uuids' ELSE '[]'::jsonb END,
  'price',CASE WHEN raw>0 THEN raw ELSE coalesce(price0,0) END,
  'quantity',coalesce(nullif(mq_qty,0),nullif(qty,0),1),'promo_type',coalesce(nullif(mq_ptype,''),ptype),
  'eff_price',nullif(verified,0),'effective_price',nullif(verified,0),'verified_discount_pct',CASE WHEN native THEN coalesce(vd_pct,0) ELSE 0 END,
  'price_evidence_status',ev,'order_action_url',coalesce(nullif(url0,''),store_url),
  'rating_value',st.rating,'review_count',coalesce(st.review_count,0),'locality',st.locality,'street_address',h->>4,'city',st.city,'latitude',st.lat,'longitude',st.lon,
  'crawled_time',coalesce(nullif(last0,''),latest),'first_seen',first0,'listing_started_at',coalesce(nullif(listed,''),first0),
  'store_first_seen',coalesce(nullif(store_first,''),frt_catalog.native_token(tokens,'ts',(h->>1)::int)))
 ||jsonb_build_object(
  'original_price',CASE WHEN drop0 THEN refprice ELSE effective END,
  'reference_price',CASE WHEN coalesce(ref0,0)>0 THEN ref0 END,'seven_day_reference_price',CASE WHEN refprice>0 THEN refprice END,
  'is_new_price_drop',(present AND ((bf>>3)&1)=1)::int,'is_verified_delivery_deal',drop0 AND present,
  'archive_reference_price',CASE WHEN present THEN coalesce(frt_native_codec.num_dec(c[28]),0) ELSE 0 END,
  'archive_discount_pct',CASE WHEN present THEN coalesce(frt_native_codec.num_dec(c[29]),0) ELSE 0 END,
  'archive_savings_amount',CASE WHEN present THEN coalesce(frt_native_codec.num_dec(c[30]),0) ELSE 0 END,
  'archive_evidence_count',CASE WHEN present THEN coalesce((c[31]#>>'{}')::int,0) ELSE 0 END,
  'archive_is_price_deal',CASE WHEN present THEN (bf>>5)&1 ELSE 0 END,
  'current_price',effective,'price_direction',coalesce(nullif(frt_catalog.native_token(tokens,'pdir',(c[25]#>>'{}')::int),''),'unknown'),
  'price_change_amount',coalesce(frt_native_codec.num_dec(c[26]),0),'price_change_percent',coalesce(frt_native_codec.num_dec(c[27]),0),
  'is_price_drop',drop0::int,'discount_pct',CASE WHEN drop0 THEN pct ELSE 0 END,'savings_amount',CASE WHEN drop0 THEN coalesce(sd_amt,0) ELSE 0 END,
  'is_price_deal',(drop0 AND ((bf>>4)&1)=1)::int,'is_current_price_observation',present,'is_current_menu_observation',cur,
  'is_menu_catalog_available',true,'delivery_available',CASE WHEN cur THEN present END,'status',CASE WHEN (bf&1)=1 THEN 'active' ELSE 'inactive' END,'is_open',1,'distance_km',NULL);
 -- Preserve missing versus explicit null on optional catalog fields.
 FOREACH url0 IN ARRAY ARRAY['native_promo_type','promotion_uuid','cart_campaign_uuid','cart_promo_label','is_available','is_sold_out','availability_state'] LOOP
  IF cw ? url0 THEN row0:=row0||jsonb_build_object(url0,cw->url0);END IF;
 END LOOP;
 RETURN jsonb_build_object('card',row0,'price_cents',floor(coalesce(price0,0)*100+0.5)::bigint);
END $fn$;

CREATE OR REPLACE FUNCTION frt_catalog.native_deal_entry(g text,id0 int,ord0 int) RETURNS bytea
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $$
DECLARE b bytea:=frt_catalog.native_index(g,'d:'||id0::text);i int;
BEGIN IF b IS NULL THEN RETURN NULL;END IF;i:=frt_native_codec.find_int(b,ord0,true);RETURN frt_native_codec.at(b,i);END $$;
CREATE OR REPLACE FUNCTION frt_catalog.native_deal(g text,id0 int,ord0 int,tokens bytea,latest text) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $$
DECLARE st frt_catalog."FRT_relational_stores"%ROWTYPE;s frt_catalog."FRT_search_store"%ROWTYPE;h jsonb;d bytea;card bytea;c jsonb;u text;sid text;j int:=ord0+1;
BEGIN
 SELECT * INTO STRICT st FROM frt_catalog."FRT_relational_stores" x WHERE x.generation=g AND x.id=id0;
 SELECT * INTO STRICT s FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;
 h:=frt_catalog.native_header(g,id0);d:=frt_catalog.native_deal_entry(g,id0,ord0);
 IF d IS NULL THEN RAISE EXCEPTION 'missing historical deal';END IF;
 card:=frt_native_codec.at(d,2);c:=frt_native_codec.j(card);
 u:=id0::text||':'||ord0::text;
 sid:=(encode(st.uuid,'hex')::uuid)::text;
 RETURN jsonb_build_object('product_id',u,'product_uuid',u,'store_id',sid,'store_uuid',sid,
 'store_name',st.name,'product_name',frt_catalog.native_text(g,'product_name',s.name_ids[j]),'category_name',frt_catalog.native_text(g,'category',s.category_ids[j]),
 'city',st.city,'locality',st.locality,'street_address',h->>4,'latitude',st.lat,'longitude',st.lon,
 'original_price',frt_native_codec.num_dec(c->1),'current_price',frt_native_codec.num_dec(c->2),'price',frt_native_codec.num_dec(c->3),
 'order_action_url',coalesce(nullif(c->>4,''),h->>5),'crawled_time',coalesce(nullif(c->>5,''),latest),'quantity',coalesce(nullif((c->>6)::int,0),1),
 'first_seen',frt_catalog.native_token(tokens,'ts',s.first_ids[j]),'discount_pct',frt_catalog.sparse_val(s.disc_ords,s.disc_vals,ord0),'savings_amount',frt_catalog.sparse_val(s.disc_ords,s.sav_vals,ord0),
 'discount_started_at',frt_native_codec.j(frt_native_codec.at(d,1)));
END $$;
CREATE OR REPLACE FUNCTION frt_catalog.native_evidence(card jsonb,o jsonb,outside boolean,batch text) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,frt_catalog AS $$
 SELECT card||jsonb_build_object('distance_km',frt_catalog.km_distance((o->>'a')::float8,(o->>'b')::float8,(card->>'latitude')::float8,(card->>'longitude')::float8),
 'delivery_observed_outside_radius',outside,'delivery_observation_batch',CASE WHEN outside THEN batch END)
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_products(g text,o jsonb) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $$
DECLARE selection jsonb;rows jsonb:='[]'::jsonb;e jsonb;card jsonb;tokens bytea;latest text;kind text:=o->>'kind';id0 int;ord0 int;d bytea;
 member jsonb;member_card jsonb;members jsonb;member_count int;store_names jsonb;
BEGIN
 IF kind='discounts' AND o->'groupDeals'='true'::jsonb AND o->>'sort' IN('price_asc','price_desc','discount_asc','discount_desc','savings_asc','savings_desc','store_name_asc','store_name_desc','product_name_asc','product_name_desc','name_asc') THEN
  selection:=frt_catalog.search_grouped_discounts(g,o);
 ELSE selection:=frt_catalog.search_products(g,o); END IF;
 IF jsonb_array_length(selection->'selected')=0 THEN RETURN jsonb_build_object('rows',rows,'total',selection->'total','hasNext',false);END IF;
 tokens:=frt_catalog.native_dict(g,'__tokens');latest:=frt_catalog.native_latest(g);
 FOR e IN SELECT value FROM jsonb_array_elements(selection->'selected') LOOP
  id0:=(e->>0)::int;ord0:=(e->>1)::int;
  IF kind='discounts' THEN card:=frt_catalog.native_deal(g,id0,ord0,tokens,latest);
  ELSE
   card:=frt_catalog.native_item(g,id0,ord0,tokens,latest)->'card';
   IF kind='newProducts' THEN card:=card||jsonb_build_object('listing_started_at',card->'first_seen');END IF;
   IF o->>'promoType'='實質降價30' THEN d:=frt_catalog.native_deal_entry(g,id0,ord0);card:=card||jsonb_build_object('discount_started_at',frt_native_codec.j(frt_native_codec.at(d,1)));END IF;
  END IF;
  card:=frt_catalog.native_evidence(card,o,(e->>2)::boolean,left(g,14));
  IF kind='discounts' AND jsonb_typeof(e->3)='array' THEN
   members:='[]'::jsonb;
   member_count:=jsonb_array_length(e->3);
   SELECT jsonb_agg(st.name ORDER BY m.ord) INTO store_names
   FROM jsonb_array_elements(e->3) WITH ORDINALITY m(value,ord)
   JOIN frt_catalog."FRT_relational_stores" st ON st.generation=g AND st.id=(m.value->>0)::int;
   FOR member IN SELECT value FROM jsonb_array_elements(e->3) WITH ORDINALITY m(value,ord)
    WHERE m.ord<=CASE WHEN o->'expandGroup'='true'::jsonb AND (o->>'pageSize')::int=1 THEN member_count ELSE 3 END LOOP
    IF (member->>0)::int=id0 AND (member->>1)::int=ord0 THEN member_card:=card;
    ELSE member_card:=frt_catalog.native_evidence(frt_catalog.native_deal(g,(member->>0)::int,(member->>1)::int,tokens,latest),o,(member->>2)::boolean,left(g,14));END IF;
    -- Only per-store fields travel on the wire; shared prices/name stay on the parent.
    members:=members||jsonb_build_array(jsonb_build_object(
     'store_name',member_card->'store_name','store_uuid',member_card->'store_uuid','product_uuid',member_card->'product_uuid',
     'city',member_card->'city','locality',member_card->'locality','street_address',member_card->'street_address',
     'order_action_url',member_card->'order_action_url','discount_started_at',member_card->'discount_started_at',
     'delivery_observed_outside_radius',member_card->'delivery_observed_outside_radius'));
   END LOOP;
   card:=card||jsonb_build_object('group_members',members,'group_count',member_count,'group_store_names',store_names);
  END IF;
  rows:=rows||jsonb_build_array(card);
 END LOOP;
 RETURN jsonb_build_object('rows',rows,'total',selection->'total','hasNext',(o->>'page')::bigint*(o->>'pageSize')::bigint<(selection->>'total')::bigint);
END $$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA frt_native_codec FROM PUBLIC,anon,authenticated;


CREATE OR REPLACE FUNCTION frt_catalog.native_store(g text,id0 int,tokens bytea) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,frt_catalog AS $$
 SELECT jsonb_build_object('store_id',s.id,'store_uuid',(encode(s.uuid,'hex')::uuid)::text,
 'store_name',s.name,'name',s.name,'city',s.city,'locality',s.locality,'rating_value',s.rating,'rating',s.rating,
 'review_count',coalesce(s.review_count,0),'total_menu_items',(h->>3)::int,'latitude',s.lat,'longitude',s.lon,
 'street_address',h->>4,'address',h->>4,'order_action_url',h->>5,
 'first_seen',frt_catalog.native_token(tokens,'ts',(h->>1)::int),
 'last_seen',frt_catalog.native_token(tokens,'ts',(h->>2)::int),'distance_km',NULL)
 FROM frt_catalog."FRT_relational_stores" s CROSS JOIN LATERAL frt_catalog.native_header(g,s.id) h
 WHERE s.generation=g AND s.id=id0
$$;
CREATE OR REPLACE FUNCTION frt_catalog.native_history(g text,id0 int,ord0 int,cur_price bigint) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE h jsonb:=frt_catalog.native_header(g,id0);rec bytea;ix int;v int;start0 int;stop0 int;observations bytea;raw bytea;f jsonb;mask bytea;
 mid int;kind0 int;menu bigint;buy0 bigint;free0 bigint;received bigint;payable bigint;i int;mi int;ei int;
 events jsonb:='[]'::jsonb;state0 jsonb;at0 text;m jsonb;
BEGIN
 IF coalesce((h->>8)::int,0)<=0 THEN RETURN events;END IF;
 rec:=frt_native_codec.at(frt_catalog.native_hist_chunk(g,(h->>8)::int),(h->>9)::int);
 IF rec IS NULL OR frt_native_codec.n(rec)=0 THEN RETURN events;END IF;
 ix:=frt_native_codec.find_int(frt_native_codec.at(rec,0),ord0);
 IF ix<0 THEN RETURN events;END IF;
 start0:=frt_native_codec.i(frt_native_codec.at(rec,1),ix);
 stop0:=frt_native_codec.i(frt_native_codec.at(rec,1),ix+1);
 observations:=frt_catalog.native_dict(g,'__batch_keys');
 FOR v IN start0..stop0-1 LOOP
  mid:=frt_native_codec.num(frt_native_codec.col_at(frt_native_codec.at(rec,2),v))::int;
  mask:=frt_native_codec.b(frt_native_codec.path(rec,ARRAY[4,mid]));
  m:=frt_native_codec.j(frt_native_codec.col_at(frt_native_codec.at(rec,3),v));
  IF m IN ('-1'::jsonb,'-2'::jsonb) THEN
    mi:=frt_native_codec.find_int(frt_native_codec.at(rec,8),v);
    menu:=coalesce(frt_native_codec.decompact_cents(frt_native_codec.j(frt_native_codec.col_at(frt_native_codec.at(rec,9),mi))),cur_price);
    IF m='-1'::jsonb THEN
      kind0:=1;ei:=frt_native_codec.find_int(frt_native_codec.at(rec,5),v);
      buy0:=frt_native_codec.num(frt_native_codec.col_at(frt_native_codec.at(rec,11),ei))::bigint;
      free0:=frt_native_codec.num(frt_native_codec.col_at(frt_native_codec.at(rec,12),ei))::bigint;
      received:=buy0+free0;payable:=menu*buy0;
    ELSE
      kind0:=2;ei:=frt_native_codec.find_int(frt_native_codec.at(rec,6),v);
      received:=1;buy0:=1;free0:=0;
      payable:=frt_native_codec.decompact_cents(frt_native_codec.j(frt_native_codec.col_at(frt_native_codec.at(rec,10),ei)));
    END IF;
  ELSIF m='-3'::jsonb THEN
    ei:=frt_native_codec.find_int(frt_native_codec.at(rec,7),v);
    f:=frt_native_codec.j(frt_native_codec.path(rec,ARRAY[13,ei]));
    menu:=(f->>0)::bigint;kind0:=(f->>1)::int;buy0:=(f->>2)::bigint;free0:=(f->>3)::bigint;
    received:=(f->>4)::bigint;payable:=(f->>6)::bigint;
  ELSE
    kind0:=0;menu:=coalesce(frt_native_codec.decompact_cents(m),cur_price);
    received:=1;payable:=menu;buy0:=1;free0:=0;
  END IF;
  IF NOT(menu>0 AND received>0 AND payable>0) THEN CONTINUE;END IF;
  state0:=jsonb_build_object('price',menu::float8/100,'quantity',received,
    'promo_type',CASE kind0 WHEN 0 THEN '無' WHEN 1 THEN '買'||buy0||'送'||free0 ELSE '直接折價' END,
    'effective_price',payable::float8/(100*received),'price_evidence_status','VERIFIED_MENU',
    'menu_quote_valid',true,'price_valid',false,'delivery_available',false);
  FOR i IN 0..length(mask)*8-1 LOOP
    IF (get_byte(mask,i/8)&(1<<(i%8)))=0 THEN CONTINUE;END IF;
    at0:=frt_native_codec.t(frt_native_codec.path(observations,ARRAY[i,1]));
    IF at0 IS NULL THEN RAISE EXCEPTION 'unknown observation';END IF;
    events:=events||jsonb_build_array(jsonb_build_object('event_time',at0,'event_type','MENU_QUOTE','new_state',state0::text));
  END LOOP;
 END LOOP;
 RETURN (SELECT coalesce(jsonb_agg(e ORDER BY (e->>'event_time') COLLATE "C",ord),'[]'::jsonb) FROM jsonb_array_elements(events) WITH ORDINALITY q(e,ord));
END $fn$;
CREATE OR REPLACE FUNCTION frt_catalog.native_find(g text,store_uuid text,product_uuid text) RETURNS integer[]
LANGUAGE plpgsql STABLE STRICT SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE id0 int;h jsonb;chunk bytea;rec bytea;ord0 int;n int;
BEGIN
 IF product_uuid ~ '^[0-9]+:[0-9]+$' THEN
  id0:=split_part(product_uuid,':',1)::int; ord0:=split_part(product_uuid,':',2)::int;
  IF EXISTS(SELECT 1 FROM frt_catalog."FRT_relational_stores" x WHERE x.generation=g AND x.id=id0 AND x.uuid=decode(replace(store_uuid,'-',''),'hex')) THEN
   SELECT cardinality(x.name_ids) INTO n FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;
   IF ord0>=0 AND ord0<coalesce(n,0) THEN RETURN ARRAY[id0,ord0];END IF;
  END IF;
  RETURN NULL;
 END IF;
 SELECT id INTO id0 FROM frt_catalog."FRT_relational_stores" x WHERE x.generation=g AND x.uuid=decode(replace(store_uuid,'-',''),'hex');
 IF id0 IS NULL THEN RETURN NULL;END IF;
 h:=frt_catalog.native_header(g,id0);SELECT cardinality(x.name_ids) INTO n FROM frt_catalog."FRT_search_store" x WHERE x.generation=g AND x.store_id=id0;n:=coalesce(n,0);
 IF n=0 THEN RETURN NULL;END IF;
 chunk:=frt_catalog.native_shop(g,(h->>6)::int);rec:=frt_native_codec.path(chunk,ARRAY[3,(h->>7)::int]);
 FOR ord0 IN 0..n-1 LOOP
  IF frt_catalog.native_product_uuid(g,chunk,rec,ord0)=product_uuid THEN RETURN ARRAY[id0,ord0];END IF;
 END LOOP;RETURN NULL;
END $fn$;
CREATE OR REPLACE FUNCTION frt_catalog.native_current_or_history(g text,sid text,pid text,hist boolean) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,frt_catalog AS $fn$
DECLARE key0 int[]:=frt_catalog.native_find(g,sid,pid);item jsonb;
BEGIN
 IF key0 IS NULL THEN RETURN CASE WHEN hist THEN '[]'::jsonb ELSE 'null'::jsonb END;END IF;
 item:=frt_catalog.native_item(g,key0[1],key0[2],frt_catalog.native_dict(g,'__tokens'),frt_catalog.native_latest(g));
 IF NOT hist THEN RETURN item->'card';END IF;
 RETURN frt_catalog.native_history(g,key0[1],key0[2],(item->>'price_cents')::bigint);
END $fn$;


REVOKE ALL ON FUNCTION frt_catalog.native_dict(text,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_dict(text,text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_index(text,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_index(text,text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_shop(text,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_shop(text,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_hist_chunk(text,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_hist_chunk(text,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_header(text,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_header(text,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_token(bytea,text,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_token(bytea,text,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_text(text,text,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_text(text,text,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_latest(text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_latest(text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_ref_uuid(text,bytea,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_ref_uuid(text,bytea,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_local_uuid(text,bytea,bytea,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_local_uuid(text,bytea,bytea,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_product_uuid(text,bytea,bytea,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_product_uuid(text,bytea,bytea,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_short_url(text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_short_url(text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_item(text,int,int,bytea,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_item(text,int,int,bytea,text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_deal_entry(text,int,int) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_deal_entry(text,int,int) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_deal(text,int,int,bytea,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_deal(text,int,int,bytea,text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_evidence(jsonb,jsonb,boolean,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_evidence(jsonb,jsonb,boolean,text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_products(text,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_products(text,jsonb) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_store(text,int,bytea) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_store(text,int,bytea) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_history(text,int,int,bigint) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_history(text,int,int,bigint) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_find(text,text,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_find(text,text,text) TO frt_catalog_reader;
REVOKE ALL ON FUNCTION frt_catalog.native_current_or_history(text,text,text,boolean) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION frt_catalog.native_current_or_history(text,text,text,boolean) TO frt_catalog_reader;