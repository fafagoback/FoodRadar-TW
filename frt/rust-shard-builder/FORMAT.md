# DB16 靜態地理分片相容契約

唯讀盤點基準：[7512e7fd361087d63df2ebf4eab646a5e35d880f](https://github.com/fafagoback/FoodRadar-TW/tree/7512e7fd361087d63df2ebf4eab646a5e35d880f)。這是相容既有格式的隔離實驗，**不是新的公開資料協定**。以基準中的 [FRT_DECOUPLE_FROM_FR.md](../FRT_DECOUPLE_FROM_FR.md)、[FRT_PIPELINE_OPTIMIZATION.md](../FRT_PIPELINE_OPTIMIZATION.md) 為約束；01/DB00–15/DB16 驗收與 HF 寫入、02 雙站發布、03 清理、04 keepalive 及現行前端皆不動。

## 1. 範圍、輸入、信任邊界

逐一對讀 [release.py](../sql-serving/release.py)、[native.py](../sql-serving/native.py)、[direct_state.py](../sql-serving/direct_state.py)、[project.mjs](../sql-serving/project.mjs)、[build_shards.py](../cf-static/build_shards.py) 與現行 [web/frt-static-client.js](../../web/frt-static-client.js)。原需求的 cf-static/static-catalog-client.js 在本基準已不存在；以解耦後實際網頁引用的解碼器為準。另檢閱 src/compact_web_v2.py、src/compact_web_v10.py、src/relational_overlay_v9.py、src/fr_db/{state_pack,frt_serving_preprocess}.py。

- 正式 CPU 路徑：StateCollection → build_native(static=True,direct_static=True) → project.mjs --static-only → build_from_native。FRT_LEGACY_STATIC_CODEC=1 是另一個歷史對照模式；本次目標為目前 direct-msgpack-v1，不把淘汰的 SQL 路徑當速度基準。
- 不直接執行 release() 做本地基準。它會取得 HF Token、檢查/持久化歷史 checkpoint，以及生成 receipt；這些 I/O 及後續正式部署不屬於隔離 CPU 測試。
- **stores.pack.zst**：連續的獨立 Zstandard frame，解開每筆為 UTF-8 JSON，形狀為 {store_uuid,shop:[store_object,product_objects,quote_rows]}。**stores.index.json.zst**：{format:"frt-store-state-pack-v1",stores:{uuid:[offset,compressed_size,sha256_of_uncompressed_UTF8]}}。檢查每個 frame 大小與 offset 正值、依 offset 排序連續且無空洞，最終 cursor 等於 pack 長度；驗證原始 UTF-8 bytes 的 SHA256，以及外層 uuid 和 shop[0].store_uuid 均等於 index uuid。不可只驗 compressed SHA。
- **verified.json.zst**：format=frt-db16-verified-state-v1；source_run_id、metadata.latest_batch、counts.stores、各 store ID 均須與可信 plan 一致，store IDs 是 plan.weights 的子集。批次記錄 batches、metadata、store_columns、product_columns 等保留既有架構。State 的 history cutoff 應與 plan.retention_at 計算結果一致。
- CLI 還需要 **可信 plan 與 delivery roster**；只有三個 State 檔案不足以可靠重建所有 scoped 語境。frt_serving_preprocess.scoped_for_plan 依序看 staged[batch_id].scoped、previous.metadata.scoped、無 selected_batches 時的 previous 批次覆蓋數。roster 的 source.batch_id、source_run_id、來源身分、清單與 roster 雜湊應沿用既有驗證方式，不能自行猜測或從 Golden 抄來。網格點為既有 seed、coords 及每點店家 membership。
- 准許有界緩衝或磁碟 scratch，禁止將全 2.96 億筆報價膨脹成無界物件佇列。現有 Python 有兩筆店 LRU，另可使用 serving-index.json.zst 指向 serving-workers/*，以及 row-cache-index.json.zst + row-cache/*。worker serving frame 為 frt-serving-preprocess-v1、含 raw_sha、sid、latest、scoped、counts、tokens、defs、store、quick、prices、candidates、freq、keys、history；格式、店 UUID、公用 source hash、batch 語境與各計數須吻合；frame hash 針對壓縮 bytes。row-cache 另驗 format=frt-db16-row-cache-v1、欄位契約、店集合、來源 raw_sha 與商品/觀測數；cache 可以失效但不改 canonical State。ServingCache 在磁碟不足時回退，有 2 GiB 保留空間。正式性能須和命中這些 sidecar 的 baseline 比，不能只比冷解壓。

## 2. 全站字典、店家/商品索引、業務規則

依 src/compact_web_v2.py 的 _build_token_pools / _pack_v3_records、src/compact_web_v10.py 的 geographic_key / build_frontend_blocks、relational_overlay_v9.py、frt_serving_preprocess.py：

1. State 以 UUID 排序，穩定編出 **1-based** store id；每店 product 先依 product_uuid 排序得到原始 ordinal。原始 ordinal 並非公開 ordinal。原始商品過濾為 active store 且 quick flags&1，才按 (global category token, global name token, original ordinal) 排序，最後從 0 enumerate 公開 ordinal。公開 id 是 "sid:ord0"。deep link、history 和 deal card 必須與相同映射同行；不能使用原始 UUID 排序的位置。
2. product_name、category、tokens 全站共同建池，既有 Python sorted 採 Unicode code-point 順序，而不是 JS 筆畫。字串 ID 0-based、segment 長度 2048，name/category dictionary segment suffix 補足六位；timestamp、promotion、evidence、price direction、availability、native promo、cart label 的 token 類別按既有名 ts,ptype,ev,pdir,avail,npromo,clabel。缺失 token 是 -1；不是字串 "None" 或 0。價格先以全站 encounter 順序去重合法的 (original_cents,effective_cents,quantity,promotion)，再依使用 frequency 的 Counter.most_common() 重編為 **1-based** ID；平票維持首次遇見順序（非 HashMap 任意順序）。沒有使用頻率但 legacy price rows 存在時保留原最小 ID。
3. shop/native chunk 依 Morton geographic order（有效位置先、missing 最後，tie=sid）排列。Morton 用 int((lat+90)*10000)、int((lon+180)*10000) 的 22-bit 交纏，**不改公開座標精度**；首 detail chunk 16 店、後續每 96 店，history chunk 每 256 店記錄，shared UUID chunk 2048。公開 cell 按字串 cell key 排，店按 numeric sid；與 native Morton order 是兩種不同的排序，關乎資料雜湊與容量。
4. **shared_descs 的特殊情況**：目前 direct static 模式跳過舊 v10 跨 chunk UUID/description 掃描，shared_descs 在 native 是空陣列，舊描述在 chunk pool，Cell 公開 names/descs 為依首次使用的區域 remap；不代表允許對各 cell 自行重編全域 category/name/price/ordinal。維持全站唯讀 pool 同一語意與數值身份，局部重映射僅用於既有公開 schema。禁止新增不相容全站欄位、換成每工作機独立價錢 ID，或把 global category 改 local。
5. latest 取經驗證 batch rows 的最大時間字串。無時區時間以 UTC+8 解讀。scoped recent 表示 end-23h <= seen < end 且無 missing_streak，並要求 store.status == "active"；最新時間相等的 store 不走 recent 判定。非 scoped 不保留較舊店。23h+1秒是出界，不能改 24h。**60 天歷史 State 留存仍由 DB16 上游負責**；原型不刪改歷史 State。已下架商品雖仍可有歷史，公開只對已通過條件的 ordinal 產出。
6. searchable 條件：store active、item.status=active、item.last_seen=store.last_seen、effective price>0、store/item.is_open=1。不可把 searchable 和有即時可驗證外送價混為一談。native evidence=VERIFIED_MENU；current menu 要求目前店、同次觀察、雙方 open 與 native；verified 還要求 delivery_available=1、不是 sold_out=true 或 available=false；current price observation 另需 raw price>0。平台折扣要 native verified pct>0 且 promo 可辨識為買X送Y或直接折價。七日降價須原規則、price-current、參考價>實質價，deal flag 再要求 seven_day_is_price_deal。新商品規則 store_first <= latest-7日 < product_first <= latest，新店則 latest-7日 < store_first <= latest。注意 listing_started_at 與 product.first_seen 可能不同，public first-token 與 listed-token 不能合併。
7. quick search flags bit 0～7：searchable、price-deal、price-drop、current-price、new-product、platform-promo、all-promo、positive verified-price。細節 bflags 是不同 bitset：0 active、1 open、2 delivery_available、3 raw price_drop、4 7day deal、5 archive deal、6–7 availability、8–9 sold_out、10 raw price_deal、11 price_novel_vs_previous_3；availability/sold_out 兩位值為 0 absent、1 true、2 false、3 present-but-neither。不能把兩套 flags 混用。正負哨兵、None、空字串、false 和整數 0 不能互換。
8. JS 投影用既有 reader-core、seed_mesh、deliveryProjection；Chinese stroke ranks 使用 Intl.Collator("zh-TW-u-co-stroke",{numeric:true,sensitivity:"base"})，排序判等共 rank，空字串 rank=0；查詢詞用 P.norm([name,locality,address].join(" "))；timestamp token 經 P.observedTime 投影成毫秒，非法為 null。**前端商品名排序另用 zh-Hant-TW collator**；前端排序採規則優先順序再 tie-break，並非 backend token index。不要 Rust 自製中文筆畫、改三角網格或以 name token 代替排序 rank。

## 3. Native 相容性中介與 generation 身分

雖然實驗消除巨大 search.jsonl / item-links.jsonl 的磁碟往返，既有 generation 定義依賴 native 的八表 canonical serialization，因此不能把它當作輸出 gzip 的簡單 SHA，以及不能從 Python Golden 抄 hash。以下描述的是既有參考路徑；Rust 可串流計算同等 digest 而不落地整個表。

| .jsonl table | 欄位（native.py COLUMNS；行以 key sort）| binary payload |
|---|---|---|
| relational_meta | key,value（內嵌 JSON 字串） | 無 |
| relational_stores | id,uuid,name,city,locality,lat,lon,rating,review_count,active | 無；UUID 是 \\x + 32 hex |
| relational_prices | id,original_cents,effective_cents,quantity,promotion | 無 |
| relational_frontend_index | key,payload | 有 |
| dictionary | key,payload | 有 |
| uuid_chunks | id,payload | 有（16-byte UUID 串接） |
| shop_chunks | id,payload | 有 |
| history_chunks | id,payload | 有 |

表內主鍵严格遞增；JSONL 為 UTF-8、ensure_ascii=False、sort_keys=True、separators=(",",":")、allow_nan=False、每行 trailing LF。binary row 的 payload 是 [byte_offset,payload_len]，offset 以每表連續 append 方式計算。直接模式為 frt-native-transient-msgpack-v1、detail_codec=direct-msgpack-v1、dictionary_codec=plain-text-msgpack-v1、search_codec=sql-store-columns-v1、MessagePack use_bin_type=True；保持 map/key 序、binary v. array、正負整數寬度、數值 float 等序列化等價。table inventory 行數、SHA256(line bytes)、payload_bytes、payload_sha256 均有明確語意。按 table 名字排序，每次累加 name_UTF8 + NUL + raw_32_bytes(JSONL_SHA256)，若該表有 payload 則接 raw_32_bytes(binary_SHA256)。最後 SHA256 digest hex 即 public manifest.sha256，generation=batch+"_"+sha256前16字元。native manifest.source_bytes 是未壓縮 logical bytes，不等於磁碟 scratch 或最後發布大小。

dictionary 的 key：__tokens、shared_descs、product_name:NNNNNN、category:NNNNNN、__crawl_batches、__batch_keys、__metadata。__metadata 是既有 metadata pair 序列。relational_frontend_index：
- geo_stores 每行 [sid,lat,lon,active,products,current_count,ref_count,promos,new_stores,new_products,deals,max_savings,rating]；
- store_headers:NNNNNN 每行 [sid,store_first_token,store_last_token,raw_product_count,address,compacted_url,shop_chunk_id,shop_chunk_pos,history_chunk_id,history_chunk_pos,num_products]；每 128 店，header directory key + sorted member IDs。geo_manifest 內 products/header directories；直接 search 路徑 products= []。
- delivery_points：source、roster_sha256、unmapped_store_count、points=[[id,lat,lon,block_key]...]；每 16 個 Morton 順序點一個 delivery:NNNNNN，payload [pid,count,delta_encoded_member_ids_unsigned_LEB128]。sql-deal:<sid> 為 [ord0,discount_started_at,deal_card] 清單，原 deal_card 含 product UUID、reference/effective/raw 金額編碼、URL 差異、last_seen、qty。
- direct search.jsonl 每行 [sid, nameIDs[], categoryIDs[], priceIDs[], flags[], discount[], savings[], verified_discount[], listed/seenIDs[], firstIDs[]]（每欄同長）。project.mjs 檢查 9 欄、header count、連續 ordinal、price IDs 存在及整數範圍（不大於 int32）、flags 0..255；並檢查搜尋檔 byte/hash/products 和整體 store/links counts。此檔不另直接計入八表 identity；projection 中 hardlink（EXDEV fallback copy），不重寫直接 search。
- item-links.jsonl [sid,[section/subsection UUID strings],[[ord0,base64url(item_uuid無padding),section_index,subsection_index]...]]；此檔不直接計入八表 identity。公開 FRTL 是另一種二進位格式（第 6 節）。

Native shop detail chunk [empty bytes,empty bytes,plain description list,records]；record [store_meta,cols,0]；store_meta 原為 [first_ts,last_ts,open,status,missing_streak]，公開 product 只取前三個。原 compact detail 欄位從 0 到 43 順序如下，保留索引及 stripped constants 才能正確計算原生身分：

```text
0 puuid_is_seq      1 puuid_nonseq_refs   2 local_map
3 desc_refs         4 price_ex           5 mq_p_ex
6 mq_eff_ex         7 eff_p             8 qty_ex
9 mq_qty_ex         10 ptype_ex         11 mq_ptype_ex
12 order_url        13 first_ex         14 listed_ex
15 last             16 mstreak          17 rprices
18 bflags           19 ev_status        20 ref_p
21 sd_ref           22 sd_pct_ex        23 sd_amt_ex
24 d_pct_ex         25 d_amt_ex         26 pdir
27 pchg_amt         28 pchg_pct         29 ar_ref
30 ar_pct           31 ar_amt           32 ar_cnt
33 vd_pct_ex        34 cw_disp          35 cw_npromo
36 cw_avail         37 cw_clabel        38 cw_puuid
39 cw_cuuid         40 sec_combos       41 cw_secs
42 cw_subsecs       43 cw_extra
```

direct static shop_chunk 的 0,1 固定空 bytes/list；依 native._STRIP_SHOP_COLS 固定 2:[1,0]、14:[1,0]、26:[1,-1]、27–32:[1,0]、38/39:[1,-1]、40:[-1]、41:[1,0]。這不是要求額外保留前端不用的功能，純為原有 native digest 相容。static_column 以 type-sensitive 常數列、特例 sparse（n>12 且首值 count >= 7/8）、byte 列（0–255）、一般列表決定編碼；native 轉換 kind2 delta→kind0、kind4/6→kind6 absolute sparse。解碼 kind0 list、1 constant、3 little bit mask、5 bytes、6 default/index/values。店史原生記錄為 [ids,offsets,mids_col,menus_col,masks,one,two,three,combined,exM_col,exP_col,exBuy_col,exFree_col,exRaw]。相同語意但欄位排列/編碼任意修改仍會改八表 SHA，不能因此宣告完全相容。

## 4. 公開目錄、manifest 與壓縮契約

```text
_headers
data/latest.json
data/<batch>_<sha16>/manifest.json.gz
data/<batch>_<sha16>/cells/<lat_index>_<lon_index>.json.gz
   或 cells/<key>_q0..._q3.json.gz / <key>_p0...N.json.gz
data/<batch>_<sha16>/links/000.bin.gz ... <index padded >=3>.bin.gz
data/<batch>_<sha16>/hist/000.json.gz ... 255.json.gz
   或 hist/<bucket>_p0...N.json.gz
```

latest.json 不壓縮、compact UTF-8 JSON，順序 generation,batch,sha256,manifest；manifest 是相對路徑。_headers 原樣保留無 CORS 誤傷、data/:gen/* immutable 31536000 s，data/latest.json no-store；不能把 latest 一同 immutable。正式 release-state.json 是另一份部署 receipt，非公開目錄的一部分，勿把 HF 資訊納入公開 manifest。

manifest **欄位順序**：

| key | 意義 |
|---|---|
| format | cf-static-shards-v1 |
| generation | batch + "_" + native sha 前16字 |
| batch | verified latest batch |
| sha256 | 上節八表 identity |
| grid_deg | 0.04 |
| hist_buckets | 256 |
| link_blocks | link 實際檔數 |
| meta | metadata 即 __metadata map |
| crawl_batches | 保留的批次資料，保留順序與時間 |
| batch_keys | 歷史遮罩的全站 [batch,time] 索引 |
| tokens | ts,ptype,ev,pdir,avail,npromo,clabel |
| prices | id→[original_cents,effective_cents,quantity,promotion] |
| categories | 全域 category id 對應陣列 |
| times | token→毫秒（或 null） |
| delivery_triangles | [i,j,k,lat_i,lon_i,lat_j,lon_j,lat_k,lon_k] |
| delivery_points | point id→[lat,lon,[sid...]] |
| cells | cell key→{stores,products,bytes,[parts 或 sub]} |
| store_cell | sid 字串→實際 cell/leaf key |
| store_link_block | sid 字串→link block index |
| store_uuid_to_id | lower-case store UUID→1-based sid |
| hist_parts | **只有真的切成多檔**才出現，bucket 字串→parts count |

delivery_points 的成員 filter 和實際 cell 發布資格不同：先保留 active 或 projected products>0，公開 cell 則要求 active 且 lat/lon 都非 null；保留無座標店 State 並不表示可發布其 cell。geo membership 與 store master inventory 必須相符。三角形資料直接取自 JS 投影，不增删、不改座標排序。前端實際 scope 為半徑（0.1–5 km）與所在三角 **三點共同觀測**合集；不是單點/兩點聯集，店座標距離超出半徑也可經三點共同觀測正當加入。UI 查詢同一個 store 不得重複。

全部壓縮使用 gzip level 9、mtime=0；JSON 序列化為 compact UTF-8、ensure_ascii=False，沿用原 key insertion order 及數值表示。不得用低 level、變大 frame、縮減欄位或修改精度換速度。不同 zlib/runtime 的數值或 gzip implementation 亦可能造成 bit identity 差異，必須實測。Linux Python 參考環境 gzip OS byte 等 header bytes 宜依同機基準；不得以只比較解壓後 JSON 當作容量合格。

- 每份 versioned data 檔案必須 **嚴格小於 25 MiB (26,214,400 B)**，等於上限不合格。包含 manifest。原生 summary stores 是公開 Cell store 計數，products 是實際公開 item rows；total_bytes=cell_bytes+link_bytes+hist_bytes+manifest_bytes，max_file_bytes 為整個 versioned data directory 最大單檔（不是配置的上限）。若計算整份公開目錄另加 _headers 與未壓縮 latest.json。
- 主格 key=floor(lat/0.04)+"_"+floor(lon/0.04)，負數亦須 floor 不能截零。cells meta.bytes 是各 leaf/part 壓縮 bytes 加總；sub 葉序為 quadrant 0,1,2,3 遞迴，b=[lat0,lat1,lon0,lon1] 取六位小數；midpoint >= 往北/東側，最大 quadtree depth=3。store_cell 指向實際 leaf key。
- 超限：若有至少 2 個非空 quadrant 則遞迴；否則按 numeric sid 二分 stores。單一大店可再沿 item 序二分，皆重建本地 name/desc index，前端合成 parts 保留唯一 store row 與 item list。若連單一 item 都超限直接報錯。一般 cell meta.stores=原 store 數，不可用重複出現在 multipart 的 store row 數重算總量。
- Python shards 已有 4-thread gzip pool，最多 4 cell jobs、2 pending link jobs，FIFO 收結果使 block 編號確定。Rust 加速不只是把原本所有程式假定為單核；既有壓縮本來就部分平行。

## 5. Cell payload 精確欄位

外層 object key 順序 names,descs,stores,items；names/desc 區域陣列依最先出現 intern，split 時依新 part 的 actual references 重新 intern。items map 是 sid 字串→public item row 清單。

| Store index | 欄位 | Store index | 欄位 |
|---:|---|---:|---|
| 0 | sid | 12 | current_count |
| 1 | store UUID | 13 | ref_count |
| 2 | name | 14 | promos |
| 3 | city | 15 | new_stores |
| 4 | locality | 16 | new_products |
| 5 | latitude | 17 | deals |
| 6 | longitude | 18 | max_savings |
| 7 | rating（可 null） | 19 | store_first_ts_token |
| 8 | review_count | 20 | store_last_ts_token |
| 9 | JS store_name_rank | 21 | raw_product_count |
| 10 | JS store_search_norm | 22 | address |
| 11 | published products | 23 | order URL |

| Item index | 欄位 |
|---:|---|
| 0 | ord0（公開 SKU ordinal） |
| 1 | Cell local names index |
| 2 | global category token |
| 3 | global price ID |
| 4 | search flags |
| 5 | discount percent |
| 6 | savings amount |
| 7 | verified/platform discount percent |
| 8 | listed/seen timestamp token |
| 9 | product first_seen timestamp token |
| 10 | local desc index；-1=null、-2=""、>=0為 local text |
| 11 | raw price |
| 12 | menu_quote_price |
| 13 | menu_quote_effective_price |
| 14 | effective_price |
| 15 | quantity |
| 16 | menu_quote_quantity |
| 17 | promo_type string |
| 18 | menu_quote_promo_type string |
| 19 | item URL override，等於店 URL 時用 null |
| 20 | first_seen_ts token（可覆蓋 8） |
| 21 | last_seen_ts token |
| 22 | detail bflags |
| 23 | price_evidence_status token |
| 24 | reference_price |
| 25 | seven_day_reference_price |
| 26 | seven_day_discount_pct |
| 27 | seven_day_discount_amount |
| 28 | verified_discount_pct override（null 表示由前端既有規則推算） |
| 29 | display_original_price_cents（可 null） |
| 30 | native_promo_type token |
| 31 | availability_state token |
| 32 | cart_promo_label token |
| 33 | store_first_ts token |
| 34 | store_last_ts token |
| 35 | store_open |
| 36 | 可選 dealInfo，沒有則 row 完整長度 36，非一定要 append null |
| 37 | client 向後相容 legacyLinkInfo；目前 FRTL 模式不產出 |

dealInfo 7 欄為 [discount_started_at,reference_price,current_effective_price,raw_price,override_url,last_seen,quantity]。折扣起始需找既有連續相同有效單價的第一筆；若其前一筆高價未觀測到，不得捏造開始日；比對有效價 tolerance 0.005。普通商品金額用既有 currency units；global prices 和 display_original_price_cents 用 cents，注意 NULL、round、num_enc/num_dec/compact_num/decompact_float/decompact_cents 的區別。不能一律整數化或重新求近似 float。既有 ref 哨兵 -99、sd_ref=-98 等需先展開（參考價等於原價/另一欄），native desc -1/-2/negative chunk index 與 public desc index 亦不同。URL 前綴與 !escaped external、空值、相同店地址的 compact/expand 必須相反可還原。

## 6. Links：FRTL v1

取符合公開 ordinal 的有效 item UUID、section/subsection UUID。catalog_web 字串可解析 JSON；無有效 section/subsection 或 UUID 不合法則不寫 link。選首個合法 section/subsection；若只有一個 section、sub 首個等於它，優先第一個不同的合法 sub，找不到才保留相同值。

對應 FRTL .bin.gz 的未壓縮 byte sequence：

```text
46 52 54 4c 01                       # ASCII FRTL + version 1
uLEB128(section/subsection UUID count)
16 raw bytes * UUID count             # block 內首次使用順序，section 再 sub
uLEB128(nonempty store count)
repeat store:
    uLEB128(absolute sid)             # 非 delta
    uLEB128(entry count)
    repeat entry in ordinal order:
        uLEB128(ord0 - previous_ord)  # 每店 initial previous_ord=0
        uLEB128(section_uuid_index)
        uLEB128(subsection_uuid_index)
        16 raw item UUID bytes
```

unsigned LEB128 不允許負數。block-level UUID 去重是公用字典以外的**既有 link payload encoding**，不能改 global product ID。store groups 依 cell-key order，再 numeric store order（ordinal 昇序）；目前估算每店 entry_count*18+8，target=min(1,500,000,max(1024,limit//2))；達標提交 gzip，若壓縮仍 >=limit 則以店群二分，單店超限應拒絕。按 FIFO 確定 block 編號；store_link_block 僅列出確有該店 link entries 的店。同一 sid 不可拆到兩個 block。

前端 buildItemOrderUrl 僅對符合 Uber Eats store URL 的 base 加 mod=quickView & URL-encoded modctx JSON & ps=1，且不覆蓋原已有 quickView。modctx 順序 storeUuid,sectionUuid,subsectionUuid,itemUuid,showSeeDetailsCTA:true。缺 link 時實際 client 回退到原 URL；它甚至 catch 了 link block fetch/parse error，所以只看頁面成功不足以證明 FRTL 正確，應加直接用原 decoder 讀「所有」block 及逐 link triplet 驗證。測試中 Uber URL 只是合成字串，不向其發送 HTTP 請求。

## 7. Hist：lossless observation mask 與 bucket

來源 quote tuple [batch,store_uuid,product_uuid,time,menu_cents,kind,buy,free,received,original_cents,payable_cents,...]；group by 原商品 + 完整 tuple，保留每個 batch+time 位元，重覆同值 tuple 的同位元或跨店資料是錯誤。worker 本地 indices 按 (time,batch) 建，再 remap 至 verified 全站 batch_keys。只有公開 ordinals 才進入公開 hist。mask **little endian**、最低位對 batch_keys[0]，十六進位字串保留低位起算的零 byte、只 trim 最右高位零 byte。超過一 byte、缺日期、同一 variant 多次非連續觀察都是正常輸入。

hist bucket index=sid%256。JSON 形狀 {sid_string:{ord_string:[[mask_hex,menu_cents,kind,buy,free,received,payable_cents],...]}}。kind=0 普通、1 買X送Y、2 直接折價。native compact menus:
- menus=-1: exM（缺省用目前 menu）、exBuy/exFree，received=buy+free；payable=menu*buy。
- menus=-2: exM（缺省用目前 menu）、exP payable，buy=1,free=0,received=1。
- menus=-3: exRaw [menu,kind,buy,free,received,original,payable]，不可臆測成前兩種。
- 其餘普通分支 decompact_cents(menus)；若 null 用目前 menu，received=buy=1、free=0、payable=menu。
只寫 menu>0、received>0、payable>0 的 variant。保持原 variant 順序（來源先 fields 湊組排序），store order 恢復原 store_cell 順序，而非解壓 history chunk 載入順序。全 256 個桶均存在，包括空 {}。超限按數字 sid 排序後二分，不把單店內容拆成兩份互踩的物件；單店仍超限報錯，寫 hist_parts。原前端將多份桶 Object.assign 合併，decode mask 逐 bit 找 timestamp，effective_price=payable/(100*received)，price=menu/100，再依 event_time 排序。不得在實驗中抽樣歷史、截短 60 天或近似折扣。

## 8. 驗收與正式參考紀錄

先獨立用未改動 Python/Node baseline 生成 Golden，再從相同原始 State、可信 plan、roster 建 Rust public tree；不得把 Golden 的 intermediates、原生 SHA、產品 row、歷史或 FRTL 當 Rust 輸入。project-metadata.mjs 僅借用相同 JS geo/rank/timestamp 語意，實測計時納入 Node。三個測試層互補：

1. qa/parity.py：逐檔（包括 256 空桶、gzip header/mtime、manifest、latest、_headers）相同 bytes、容量分項與最大檔檢查。一欄不漏。兩次 Rust 重跑同輸入須位元組完全相同。
2. qa/fixture.py / golden.py：固定日期、獨立原始業務 oracle，驗證 23h/23h+1秒、60 天邊界、歷史跨 byte、失活、移除 SKU、跨店同名、共同全域字典、無地址/座標、中文及 emoji、促銷、切割。真正超過 25 MiB 以及縮小 cap 的高熵測試是 correctness stress，非速度推估。fixture 留存與服務快取比較冷／warm。測試程式不可修改基準的正式 Python 或前端。
3. qa/client-parity.mjs：使用實際 web/frt-static-client.js 的解碼與查詢函式，透過 localhost HTTP 讀兩套真實 gzip 成品；全商品 exact lookup、排序分頁與優惠群、所有 link blocks/triplets、歷史桶/事件、三角中心與邊界、跨半徑共同觀測。原 frt/tests/test_static_client_perf_and_filters.mjs（mock fixture）、test_multi_sort.mjs 仍需跑，另參考 test_static_scope.py 的 FRTL、quadrant/part 和 codec tests。**原 codec parity test 會移除 generation/sha256 再比，不足以宣告嚴格整檔相同**；本次不可採該捷徑。新的 client gate 也驗 identity，raw parity gate 另負責完整 manifest equality。

以下為唯讀 GitHub Actions job log 中 FRT_STATIC_SECONDS 與 FRT_NATIVE_STAGE_SECONDS，實際歷史 production 不是 Rust 實驗數據。STEP 包含額外工作；內部時間是 native+Node+shards，可避免用整個 DB16 時間誇大加速。數據各來源：
- [#422](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51023626531/job/157619975087)
- [#424](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51243356819/job/158426753971)
- [#428](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51449174358/job/159031185767)
- [#429](https://github.com/fafagoback/FoodRadar-TW/actions/runs/51488621337/job/159217261897)

| Run | 靜態產出 STEP | native + Node + shards 秒 | 內部合計 | CF 商品 | cell 數 | CF total B |
|---|---:|---|---:|---:|---:|---:|
| #422 | 36:39 | 1613.142 + 10.686 + 441.810 | 34:25.64 | 13,176,408 | 569 | 648,988,915 |
| #424 | 45:01 | 2088.851 + 9.396 + 433.644 | 42:11.89 | 12,928,000 | 571 | 641,740,231 |
| #428 | 40:06 | 1852.049 + 11.478 + 432.760 | 38:16.29 | 12,203,634 | 563 | 610,800,260 |
| #429 | **28:13** | 1275.594 + 8.977 + 329.790 | **26:54.36** | 11,951,464 | 566 | 591,075,305 |

#428 的 source_load=277.205s、token_pools=0.651s、pack_records=735.710s、search_links=822.555s；#429 的 source_load=203.939s、token_pools=0.425s、pack_records=490.014s、search_links=569.006s。#429 已達 94,788 家 State 店、305,084,513 筆歷史，公開為 64,825 店、139 link blocks，分項 cells 296,900,086B / links 219,344,619B / history 72,378,269B / manifest 2,452,331B，最大單檔 3,600,540B。**四輪均命中 prebuilt source rows、canonical raw frame decode=0**。不能把 37–45 分說成目前每輪固定耗時，也不能用 cold Python 模擬推算正式快取條件下的 Rust 加速。

同機 benchmark 報告應明示 CPU affinity/core 數、Python/Rust/Node/zlib 版本、實際 wall time、各子階段、CPU seconds/占用、整個 process tree 峰值 RSS、temp disk peak（與最後 retained files 区别）、輸出 bytes、重複輪次；synthetic dataset 與正式規模的 extrapolation 要明示假設。3–6 分鐘只是目標，須超過單純 4 核平行化可提供的效益；未以合理代表性資料證明 full-scale RSS/容量/耗時不得宣稱已達標。正式整合須待人工核可，本分支不設 feature flag、不改 workflow 預設和部署。
