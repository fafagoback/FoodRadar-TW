"""FRT direct per-store static shard preprocessor for DB workers.

Computes the exact per-store static shard payload (pricing/discount/deal flags,
local interned strings, binary item links, and local price history) directly from
verified State on the 15 DB workers (60 CPU cores), eliminating DB16's single-core
V10/SQLite/CJK/sql_native_codec round-trip.
"""
import base64
import json
import math
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import msgpack
import zstandard as zstd

from compact_checkpoint import KINDS, binary_uuid
from compact_web_v2 import _predict_vd_pct
from compact_web_v2_codecs import compact_num_enc, num_dec, num_enc
from compact_web_v10 import discount_start_at, is_new_dish, observed_time
from relational_overlay_v9 import project_overlay_inventory

SHARD_PREP_FORMAT = "frt-shard-prep-v1"
TW = timezone(timedelta(hours=8))


def latest_for_plan(plan):
    times = [str(row[1]) for row in (plan.get("previous") or {}).get("batches", []) if row[1]]
    times.extend(
        datetime.strptime(b, "%Y%m%d%H%M%S").replace(tzinfo=TW).isoformat()
        for b in plan["selected_batches"]
    )
    if not times:
        raise ValueError("Missing verified source date")
    return max(times)


def scoped_for_plan(plan):
    staged = (plan.get("staged") or {}).get(plan.get("batch_id")) or {}
    if "scoped" in staged:
        return bool(staged["scoped"])
    meta = (plan.get("previous") or {}).get("metadata") or {}
    if "scoped" in meta:
        return str(meta["scoped"]).lower() in ("1", "true", "yes")
    if not plan.get("selected_batches") and plan.get("previous"):
        batches = plan["previous"].get("batches") or []
        stores = int(plan.get("stores") or len(plan.get("weights") or {}))
        if batches and stores and int(batches[-1][2] or 0) < stores:
            return True
    return False


def _float(value):
    return float(value or 0)


def _search_number(encoded):
    value = num_dec(encoded) or 0
    return int(value) if value == int(value) else value


def _decompact_float(v):
    if v is None:
        return None
    if isinstance(v, list):
        return float(v[0])
    return float(v) if v >= 0 else -float(v) / 100.0


def _decompact_cents(v):
    if v is None:
        return None
    if isinstance(v, list):
        return int(math.floor(float(v[0]) * 100.0 + 0.5))
    return int(round(float(v) * 100.0)) if v >= 0 else int(-v)


def _uuid_bytes(value):
    if isinstance(value, (bytes, bytearray, memoryview)) and len(value) == 16:
        return bytes(value)
    if isinstance(value, str) and value:
        try:
            return uuid.UUID(value).bytes
        except ValueError:
            return None
    return None


def _pick_link_uuid_bytes(sec_values, sub_values):
    secs = [u for u in (_uuid_bytes(v) for v in (sec_values if isinstance(sec_values, list) else [])) if u]
    subs = [u for u in (_uuid_bytes(v) for v in (sub_values if isinstance(sub_values, list) else [])) if u]
    if not secs or not subs:
        return None, None
    sec, sub = secs[0], subs[0]
    if sub == sec and len(secs) == 1:
        sub = next((u for u in subs if u != sec), sub)
    return sec, sub


def _history_by_ordinal(store, products, quotes, key_map):
    ids = {p["product_uuid"]: i for i, p in enumerate(products)}
    groups = defaultdict(lambda: defaultdict(int))
    for batch, s, pid, at, menu, kind, buy, free, received, original, payable, _ in quotes:
        fields = (menu, KINDS.index(kind), buy, free, received, original, payable)
        bit = 1 << key_map[(batch, at)]
        ordinal = ids[pid]
        if s != store["store_uuid"] or groups[ordinal][fields] & bit:
            raise ValueError("Invalid verified historical observation")
        groups[ordinal][fields] |= bit
    return {
        ordinal: [
            [list(fields), mask.to_bytes((mask.bit_length() + 7) // 8, "little")]
            for fields, mask in sorted(variants.items())
        ]
        for ordinal, variants in sorted(groups.items())
    }


def _plain_text(s):
    if not isinstance(s, str):
        return s
    return s.encode("utf-16-le", "surrogatepass").decode("utf-16-le")


def prepare_store_shard(shop, latest, raw_sha, *, scoped=False):
    """Precompute all static-shard fields for one store directly from verified State."""
    store, products, quotes = shop
    products = sorted(products, key=lambda p: p["product_uuid"])
    products = [
        {
            **p,
            "catalog_web": json.loads(p.get("catalog_web") or "{}")
            if isinstance(p.get("catalog_web"), str)
            else (p.get("catalog_web") or {}),
        }
        for p in products
    ]
    sid = store["store_uuid"]
    counts = {"stores": 1, "products": len(products), "observations": len(quotes)}
    tokens = {
        field: sorted({p[field] for p in products if isinstance(p.get(field), str)})
        for field in ("product_name", "category", "description")
    }
    logical = SimpleNamespace(
        scoped=scoped,
        parts=[SimpleNamespace(d=tokens)],
        shops=lambda: iter([(store, products, quotes)]),
        stats=lambda: counts,
        batch_rows=lambda: [(None, latest)],
    )
    projection = project_overlay_inventory(logical, include_definitions=False)
    quick = projection["fast_shops"][0]
    price_by_id = projection["price_by_id"]

    latest_time = observed_time(latest)
    if latest_time is None:
        raise ValueError("Missing verified source date")

    store_active = int(bool(quick[8]))
    store_first_str = quick[9]
    store_last_str = quick[10]
    store_first_t = observed_time(store_first_str)
    new_store = bool(
        store_active
        and store_first_t is not None
        and latest_time - 7 * 86400 < store_first_t <= latest_time
    )
    store_url = quick[13] or ""
    st_first_raw = store.get("first_seen")
    st_last_raw = store.get("last_seen")
    st_open = store.get("is_open", 1)

    keys = sorted({(q[0], q[3]) for q in quotes}, key=lambda k: (k[1], k[0]))
    key_map = {k: i for i, k in enumerate(keys)}
    ph_by_old = _history_by_ordinal(store, products, quotes, key_map) if (store_active and quotes) else {}

    # Exact product order matching compact_web_v2._pack_v3_records:
    # (category_token, name_token, original_index) where None maps to -1 (sorts before strings).
    sprods = [p for p in quick[11] if store_active and (int(p[4]) & 1)]
    ordered_sprods = sorted(
        sprods,
        key=lambda p: (
            products[int(p[0])].get("category") is not None,
            str(products[int(p[0])].get("category") or ""),
            products[int(p[0])].get("product_name") is not None,
            str(products[int(p[0])].get("product_name") or ""),
            int(p[0]),
        ),
    )

    # Local interning tables to keep per-store msgpack compact.
    local_names, name_map = [], {}
    local_descs, desc_map = [], {}
    local_cats, cat_map = [], {}
    local_prices, price_map = [], {}
    local_ts, ts_map = [], {}
    local_ev, ev_map = [], {}
    local_npromo, npromo_map = [], {}
    local_avail, avail_map = [], {}
    local_clabel, clabel_map = [], {}

    def intern(lst, mp, val):
        if val is None:
            return -1
        s = str(val)
        idx = mp.get(s)
        if idx is None:
            idx = len(lst)
            mp[s] = idx
            lst.append(s)
        return idx

    def intern_text(lst, mp, val):
        if val is None:
            return -1
        s = _plain_text(str(val))
        idx = mp.get(s)
        if idx is None:
            idx = len(lst)
            mp[s] = idx
            lst.append(s)
        return idx

    def intern_price(pr_tuple):
        idx = price_map.get(pr_tuple)
        if idx is None:
            idx = len(local_prices)
            price_map[pr_tuple] = idx
            local_prices.append(list(pr_tuple))
        return idx

    def intern_opt_cw(cw, key, lst, mp):
        if key not in cw:
            return -1
        v = cw[key]
        if v is None:
            return -2
        return intern(lst, mp, v)

    st_h_first = intern(local_ts, ts_map, store_first_str)
    st_h_last = intern(local_ts, ts_map, store_last_str)
    sm_first = intern(local_ts, ts_map, st_first_raw)
    sm_last = intern(local_ts, ts_map, st_last_raw)

    summary = [0, 0, 0, 0, int(new_store), 0, 0, 0.0]
    items_out = []
    links_out = []
    hist_out = {}

    for ord0, p in enumerate(ordered_sprods):
        old_ord = int(p[0])
        r = products[old_ord]
        cw = r.get("catalog_web") or {}
        pr = price_by_id[int(p[3])]
        local_pid = intern_price(pr)

        first = r.get("first_seen")
        last_seen = r.get("last_seen")
        new = is_new_dish(store_first_str, first, latest)
        ev_raw = r.get("price_evidence_status")
        native = ev_raw == "VERIFIED_MENU"
        raw_mq_eff = r.get("menu_quote_effective_price")
        verified = native and _float(raw_mq_eff) > 0
        flags = (
            (int(p[4]) & 15)
            | (int(new) << 4)
            | (int(bool(p[9])) << 5)
            | (int(bool(p[10])) << 6)
            | (int(verified) << 7)
        )
        vpct = _float(r.get("verified_discount_pct")) if p[9] and native else 0
        deal = bool(flags & 2)

        disc_val = _search_number(num_enc(p[5]))
        sav_val = _search_number(num_enc(p[6]))
        ver_val = _search_number(num_enc(vpct))

        deal_info = None
        if deal:
            raw_d = _float(r.get("menu_quote_price") or r.get("price"))
            ver_d = _float(raw_mq_eff)
            eff_d = ver_d if ver_d > 0 else raw_d
            card_ref = num_enc(_float(r.get("seven_day_reference_price")))
            card_eff = num_enc(eff_d)
            card_raw = num_enc(raw_d)
            card_url = r.get("order_url") if r.get("order_url") != quick[13] else None
            card_qty = r.get("menu_quote_quantity") or r.get("quantity") or 1
            d_started = discount_start_at(
                ph_by_old.get(old_ord, []),
                keys,
                num_dec(card_eff),
                str(last_seen or latest),
            )
            deal_info = [
                d_started,
                num_dec(card_ref),
                num_dec(card_eff),
                num_dec(card_raw),
                card_url or "",
                last_seen or "",
                int(card_qty) if card_qty else 1,
            ]

        summary[0] += 1
        summary[1] += bool(flags & 8)
        summary[2] += _float(p[5]) > 0
        summary[3] += bool(p[10])
        summary[5] += new
        summary[6] += deal
        summary[7] = max(summary[7], _float(p[6]))

        # Exact value semantics matching compact_web_v2 + build_shards:
        has_vprice = bool((flags & 128) and pr[1] > 0)
        raw_p = r.get("price")
        enc_p = num_enc(raw_p)
        price0 = pr[0] / 100.0 if enc_p == pr[0] else _decompact_float(compact_num_enc(enc_p))

        raw_mq_p = r.get("menu_quote_price")
        enc_mq_p = num_enc(raw_mq_p)
        mq_price = price0 if enc_mq_p == enc_p else _decompact_float(compact_num_enc(enc_mq_p))

        enc_mq_eff = num_enc(raw_mq_eff)
        default_mq_eff = pr[1] if (ev_raw == "VERIFIED_MENU" and raw_mq_eff is not None and float(raw_mq_eff) > 0) else None
        mq_eff = (pr[1] / 100.0 if has_vprice else None) if enc_mq_eff == default_mq_eff else _decompact_float(compact_num_enc(enc_mq_eff))

        raw_eff = r.get("effective_price")
        if raw_eff == raw_p:
            eff = price0
        elif raw_eff is None:
            eff = None
        elif raw_eff == raw_mq_eff:
            eff = mq_eff
        else:
            eff = _decompact_float(compact_num_enc(num_enc(raw_eff)))

        raw_qty = r.get("quantity")
        qty = pr[2] if raw_qty == pr[2] else (None if raw_qty is None else int(raw_qty))
        raw_mq_qty = r.get("menu_quote_quantity")
        default_mq_qty = pr[2] if (ev_raw == "VERIFIED_MENU" and raw_mq_eff is not None and float(raw_mq_eff) > 0) else None
        mq_qty = (pr[2] if has_vprice else None) if raw_mq_qty == default_mq_qty else (None if raw_mq_qty is None else int(raw_mq_qty))

        ptype = r.get("promo_type")
        mq_ptype = r.get("menu_quote_promo_type")

        p_url = r.get("order_url")
        u_ov = None if p_url == store_url else p_url

        seen_id = intern(local_ts, ts_map, p[7])
        first_id = intern(local_ts, ts_map, first)
        last_id = intern(local_ts, ts_map, last_seen)

        dv = r.get("description")
        if dv is None:
            desc_id = -1
        elif dv == "":
            desc_id = -2
        else:
            desc_id = intern_text(local_descs, desc_map, dv)

        cw_avail_flag = 0 if "is_available" not in cw else (1 if cw["is_available"] is True else (2 if cw["is_available"] is False else 3))
        cw_sold_flag = 0 if "is_sold_out" not in cw else (1 if cw["is_sold_out"] is True else (2 if cw["is_sold_out"] is False else 3))
        bflags = (
            (1 if r.get("status") == "active" else 0)
            | ((1 if int(r.get("is_open") or 0) == 1 else 0) << 1)
            | ((1 if int(r.get("delivery_available") or 0) == 1 else 0) << 2)
            | ((1 if int(r.get("is_price_drop") or 0) == 1 else 0) << 3)
            | ((1 if int(r.get("seven_day_is_price_deal") or 0) == 1 else 0) << 4)
            | ((1 if int(r.get("archive_is_price_deal") or 0) == 1 else 0) << 5)
            | (cw_avail_flag << 6)
            | (cw_sold_flag << 8)
            | ((1 if int(r.get("is_price_deal") or 0) == 1 else 0) << 10)
            | ((1 if int(r.get("price_novel_vs_previous_3") or 0) == 1 else 0) << 11)
        )

        ev_id = intern(local_ev, ev_map, ev_raw)
        enc_ref = num_enc(r.get("reference_price"))
        enc_sd_ref = num_enc(r.get("seven_day_reference_price"))
        ref0 = price0 if enc_ref == enc_p else _decompact_float(compact_num_enc(enc_ref))
        sd_ref = ref0 if enc_sd_ref == enc_ref else (price0 if enc_sd_ref == enc_p else _decompact_float(compact_num_enc(enc_sd_ref)))

        dpct_v = num_enc(p[5])
        dsav_v = num_enc(p[6])
        enc_sd_pct = num_enc(r.get("seven_day_discount_pct"))
        enc_sd_amt = num_enc(r.get("seven_day_discount_amount"))
        sd_pct = (disc_val or 0.0) if enc_sd_pct == dpct_v else num_dec(enc_sd_pct)
        sd_amt = (sav_val or 0.0) if enc_sd_amt == dsav_v else num_dec(enc_sd_amt)

        disp_raw = cw.get("display_original_price_cents") if "display_original_price_cents" in cw else None
        raw_vd = r.get("verified_discount_pct")
        pred_vd = _predict_vd_pct(
            ev_raw,
            disp_raw,
            float(raw_mq_eff) if raw_mq_eff is not None else None,
            float(raw_p) if raw_p is not None else None,
            float(raw_eff) if raw_eff is not None else None,
        )
        vd_pct = None if (raw_vd is not None and float(raw_vd) == pred_vd) else num_dec(num_enc(raw_vd))
        disp_orig = None if ("display_original_price_cents" not in cw or disp_raw is None) else _decompact_cents(compact_num_enc(disp_raw))

        npromo_id = intern_opt_cw(cw, "native_promo_type", local_npromo, npromo_map)
        avail_id = intern_opt_cw(cw, "availability_state", local_avail, avail_map)
        clabel_id = intern_opt_cw(cw, "cart_promo_label", local_clabel, clabel_map)

        name_id = intern_text(local_names, name_map, r.get("product_name") or "")
        cat_id = intern_text(local_cats, cat_map, r.get("category"))

        row = [
            ord0,
            name_id,
            cat_id,
            local_pid,
            flags,
            disc_val or 0.0,
            sav_val or 0.0,
            ver_val or 0.0,
            seen_id,
            first_id,
            desc_id,
            price0, mq_price, mq_eff, eff,
            qty, mq_qty, ptype, mq_ptype,
            u_ov, first_id, last_id,
            bflags, ev_id,
            ref0, sd_ref, sd_pct, sd_amt, vd_pct, disp_orig,
            npromo_id, avail_id, clabel_id,
            sm_first, sm_last, st_open,
        ]
        if deal_info is not None:
            row.append(deal_info)
        items_out.append(row)

        # Binary item deep-link (16-byte raw UUIDs)
        item_b = _uuid_bytes(r.get("product_uuid"))
        sec_b, sub_b = _pick_link_uuid_bytes(cw.get("section_uuids"), cw.get("subsection_uuids"))
        if item_b and sec_b and sub_b:
            links_out.append([ord0, item_b, sec_b, sub_b])

        # Lossless price history for this active product ordinal
        variants_raw = ph_by_old.get(old_ord)
        if variants_raw:
            out_vars = []
            for fields, mask_bytes in variants_raw:
                menu, kind0, buy0, free0, received, _orig, payable = fields
                if menu > 0 and received > 0 and payable > 0:
                    out_vars.append([mask_bytes, int(menu), int(kind0), int(buy0), int(free0), int(received), int(payable)])
            if out_vars:
                hist_out[ord0] = out_vars

    store_info = {
        "uuid": sid,
        "name": store.get("name") or "",
        "city": store.get("city") or "",
        "locality": store.get("locality") or "",
        "lat": quick[4],
        "lon": quick[5],
        "rating": quick[6],
        "review_count": store.get("review_count") or 0,
        "active": store_active,
        "summary": summary,
        "h_first": st_h_first,
        "h_last": st_h_last,
        "total_products": len(quick[11]),
        "address": quick[12] or "",
        "store_url": store_url,
    }

    return {
        "format": SHARD_PREP_FORMAT,
        "sid": sid,
        "raw_sha": raw_sha,
        "latest": latest,
        "scoped": bool(scoped),
        "counts": counts,
        "store": store_info,
        "names": local_names,
        "descs": local_descs,
        "cats": local_cats,
        "prices": local_prices,
        "ts": local_ts,
        "ev": local_ev,
        "npromo": local_npromo,
        "avail": local_avail,
        "clabel": local_clabel,
        "items": items_out,
        "links": links_out,
        "keys": keys,
        "hist": hist_out,
    }


def encode_shard_prep(data):
    return zstd.ZstdCompressor(level=3).compress(msgpack.packb(data, use_bin_type=True))


def decode_shard_prep(frame, sid, raw_sha, latest, *, scoped=False):
    data = msgpack.unpackb(zstd.ZstdDecompressor().decompress(frame), raw=False, strict_map_key=False)
    if (
        data.get("format") != SHARD_PREP_FORMAT
        or data.get("sid") != sid
        or data.get("raw_sha") != raw_sha
        or data.get("latest") != latest
        or bool(data.get("scoped", False)) != bool(scoped)
        or data["counts"]["stores"] != 1
    ):
        raise ValueError("Worker shard-prep identity mismatch")
    return data
