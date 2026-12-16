-- Experimental, private SQL codec. No public grants or live catalog changes.
CREATE SCHEMA frt_native_codec;
CREATE FUNCTION frt_native_codec.u(b bytea,p integer,w integer) RETURNS bigint
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE x bigint:=0;i int;
BEGIN
 IF w NOT BETWEEN 1 AND 4 OR p<0 OR p+w>length(b) THEN RAISE EXCEPTION 'invalid offset';END IF;
 FOR i IN 0..w-1 LOOP x:=x*256+get_byte(b,p+i);END LOOP;
 RETURN x;
END $$;
CREATE FUNCTION frt_native_codec.num(b bytea) RETURNS numeric
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE t int:=get_byte(b,0);n int:=length(b)-1;v numeric:=0;i int; e int; f numeric; s int;
BEGIN
 IF t<128 THEN RETURN t;ELSIF t<160 THEN RETURN 127-t;ELSIF t=160 THEN RETURN NULL;
 ELSIF t BETWEEN 163 AND 166 THEN
  IF n<>1<<(t-163) THEN RAISE EXCEPTION 'invalid signed integer';END IF;
  FOR i IN 1..n LOOP v:=v*256+get_byte(b,i);END LOOP;
  IF get_byte(b,1)>=128 THEN v:=v-power(256::numeric,n);END IF;
  RETURN trim_scale(v);
 ELSIF t=167 THEN
  IF n<>8 THEN RAISE EXCEPTION 'invalid float';END IF;
  s:=CASE WHEN get_byte(b,1)>=128 THEN -1 ELSE 1 END;
  e:=(get_byte(b,1)&127)*16+(get_byte(b,2)>>4);
  f:=get_byte(b,2)&15;
  FOR i IN 3..8 LOOP f:=f*256+get_byte(b,i);END LOOP;
  IF e=2047 THEN RAISE EXCEPTION 'nonfinite float';END IF;
  IF e=0 THEN RETURN (s*f::float8*power(2::float8,-1074))::numeric;END IF;
  RETURN (s*(1+f::float8/4503599627370496::float8)*power(2::float8,e-1023))::numeric;
 ELSE RAISE EXCEPTION 'not a numeric node';END IF;
END $$;
-- Compatible with all existing V2 scalar and vector tags.
CREATE FUNCTION frt_native_codec.v3_leb(b bytea,p int) RETURNS int[]
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE i int;x int;v int:=0;
BEGIN
 FOR i IN 0..4 LOOP
  x:=get_byte(b,p+i);v:=v|((x&127)<<(7*i));
  IF x<128 THEN RETURN ARRAY[v,p+i+1];END IF;
 END LOOP;
 RAISE EXCEPTION 'invalid v3 varint';
END $$;
REVOKE ALL ON FUNCTION frt_native_codec.v3_leb(bytea,int) FROM PUBLIC,anon,authenticated;
CREATE FUNCTION frt_native_codec.n(b bytea) RETURNS int
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE t int:=get_byte(b,0);w int;
BEGIN
 IF t BETWEEN 190 AND 193 THEN RETURN frt_native_codec.u(b,1,4)::int;
 ELSIF t IN(170,171) THEN RETURN 0;
 ELSIF t BETWEEN 201 AND 215 THEN RETURN t-200;
 ELSIF t BETWEEN 172 AND 177 THEN w:=1<<((t-172)%3);RETURN frt_native_codec.u(b,1,w);
 ELSIF t BETWEEN 180 AND 187 THEN w:=1<<((t-180)%4);RETURN (length(b)-1)/w;
 ELSIF t=189 THEN RETURN (length(b)-1)/8;
 ELSE RAISE EXCEPTION 'not an array or map';END IF;
END $$;
CREATE FUNCTION frt_native_codec.at(b bytea,ord int) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE t int:=get_byte(b,0);n int:=frt_native_codec.n(b);w int;h int;start int;lo int;hi int;raw bytea;v bigint;sgn boolean;ls int;ds int;lp int;ln int;pair int[];i int;ref int;
BEGIN
 IF ord<0 OR ord>=n THEN RETURN NULL;END IF;
 IF t IN(192,193) THEN
  w:=get_byte(b,5);
  IF w NOT IN(1,2,4) THEN RAISE EXCEPTION 'bad template width';END IF;
  ref:=frt_native_codec.u(b,6+ord*w,w)::int;
  RETURN frt_native_codec.at(substring(b from 7+n*w),ref);
 ELSIF t IN(190,191) THEN
  ls:=9+((n+31)/32)*8;ds:=ls+frt_native_codec.u(b,5,4)::int;
  lo:=frt_native_codec.u(b,9+(ord/32)*8,4)::int;
  lp:=ls+frt_native_codec.u(b,13+(ord/32)*8,4)::int;
  FOR i IN 1..(ord%32) LOOP
   pair:=frt_native_codec.v3_leb(b,lp);lo:=lo+pair[1];lp:=pair[2];
  END LOOP;
  pair:=frt_native_codec.v3_leb(b,lp);ln:=pair[1];
  IF ln<=0 OR ds+lo+ln>length(b) THEN RAISE EXCEPTION 'invalid v3 bounds';END IF;
  RETURN substring(b from ds+lo+1 for ln);
 ELSIF t BETWEEN 180 AND 187 THEN
  w:=1<<((t-180)%4);raw:=substring(b from 2+ord*w for w);
  IF t>=184 AND get_byte(raw,0)>=128 THEN
   -- Unsigned vector with a high bit: widen to a signed scalar. Original values fit int64.
   IF w=8 THEN RAISE EXCEPTION 'uint64 outside signed range';END IF;
   raw:=decode(repeat('00',w),'hex')||raw;w:=w*2;
  END IF;
  RETURN set_byte(decode('00','hex'),0,163+CASE w WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 4 THEN 2 ELSE 3 END)||raw;
 ELSIF t=189 THEN RETURN decode('a7','hex')||substring(b from 2+ord*8 for 8);
 ELSIF t BETWEEN 201 AND 215 THEN w:=1;h:=1;
 ELSIF t BETWEEN 172 AND 177 THEN w:=1<<((t-172)%3);h:=1+w;
 ELSE RAISE EXCEPTION 'invalid container';END IF;
 start:=h+(n-1)*w;
 lo:=CASE WHEN ord=0 THEN 0 ELSE frt_native_codec.u(b,h+(ord-1)*w,w) END;
 hi:=CASE WHEN ord=n-1 THEN length(b)-start ELSE frt_native_codec.u(b,h+ord*w,w) END;
 IF hi<=lo OR start+hi>length(b) THEN RAISE EXCEPTION 'invalid child bounds';END IF;
 RETURN substring(b from start+lo+1 for hi-lo);
END $$;
CREATE FUNCTION frt_native_codec.path(b bytea,ords int[]) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE x int;
BEGIN FOREACH x IN ARRAY ords LOOP b:=frt_native_codec.at(b,x);EXIT WHEN b IS NULL;END LOOP;RETURN b;END $$;
CREATE FUNCTION frt_native_codec.j(b bytea) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE t int:=get_byte(b,0);n int;i int;x jsonb;v jsonb;key text;
BEGIN
 IF t<160 OR t BETWEEN 163 AND 167 THEN RETURN to_jsonb(frt_native_codec.num(b));
 ELSIF t=160 THEN RETURN 'null'::jsonb;
 ELSIF t=161 THEN RETURN 'false'::jsonb;
 ELSIF t=162 THEN RETURN 'true'::jsonb;
 ELSIF t=168 THEN RETURN to_jsonb(convert_from(substring(b from 2),'UTF8'));
 ELSIF t=169 THEN RETURN jsonb_build_object('$b',replace(encode(substring(b from 2),'base64'),E'\n',''));
 ELSIF t IN(171,191,193) OR t BETWEEN 175 AND 177 THEN
  n:=frt_native_codec.n(b);x:='{}'::jsonb;
  FOR i IN 0..n/2-1 LOOP
   key:=frt_native_codec.j(frt_native_codec.at(b,2*i))#>>'{}';
   v:=frt_native_codec.j(frt_native_codec.at(b,2*i+1));
   x:=x||jsonb_build_object(key,v);
  END LOOP;RETURN x;
 ELSE
  n:=frt_native_codec.n(b);
  SELECT coalesce(jsonb_agg(frt_native_codec.j(frt_native_codec.at(b,k)) ORDER BY k),'[]'::jsonb) INTO x FROM generate_series(0,n-1) k;
  RETURN x;
 END IF;
END $$;
REVOKE ALL ON SCHEMA frt_native_codec FROM PUBLIC,anon,authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA frt_native_codec FROM PUBLIC,anon,authenticated;
