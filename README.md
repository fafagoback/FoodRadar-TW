# FoodRadar-TW (FRT)

## 核心原則：唯一 FR 核心程式 + 全台座標覆蓋

This is **FoodRadar with nationwide Taiwan coordinates and independent storage**.

- The **only application-core source** is [fafagoback/FoodRadar](https://github.com/fafagoback/FoodRadar). FRT does not check in copies of FR `src/`, `scripts/`, `tests/` or `web/`.
- `frt/bootstrap.py` fetches the **immutable tested FR commit** specified in `config.json` (`fr_core_sha`) on every Actions runner, copies FR runtime code into the ephemeral workspace, overlays `frt/national_discovery.py` and FRT resource identifiers, and preserves compatibility with FRT's existing 60-day `State/current` checkpoint.
- `frt/prepare_web.py` fetches `fr_web_sha` (`web/` + SQLite site scripts) and adds `frt/location.js` for coordinate radius filtering while leaving all rendering, pricing, and HTTP Range SQLite queries (`compact-web-v2`) to FR core.
- `data/seeds/taiwan_scan_points_3km_land_only.csv` is the 1,558-point nationwide scan grid.
- `frt/national_discovery.py` is the **only FRT functional adapter**: 15 discovery workers scan the 1,558 coordinates via FR's `scan_single_point` and `worker_threads.run_fixed` (fixed max 8 threads), deduplicate by canonical UUID, and emit `foodradar-shared-feed-v1`. From `dynamic_crawl.py init` onward, FR's unified crawl, `stream_ingest.py`, 15-worker DB stage, `frt/build_serving_db.py`, `publish_relational_overlay_v9.py`, Pages deploy, and 60-day retention share FR code.
- FRT resources: Hugging Face `hub-google/Foodradar-TW` (`Raw/`, `State/current/`, `DB/current.json`), `frt-task-pool` / shared OIDC `foodradar-db-pool`, and GitHub Pages (`https://fafagoback.github.io/FoodRadar-TW/`).
- **Three production workflows**:
  1. `FRT 01｜全台資料爬取` (`.github/workflows/crawl.yml`)
  2. `FRT 02｜SQLite DB 製作` (`.github/workflows/build-db.yml`)
  3. `FRT 03｜SQLite 發布、網站部署與清理` (`.github/workflows/pages.yml`)

02 runs after a successful 01 and reads its verified HF Raw receipt. 03 downloads the SQLite from the successful 02 run, verifies and publishes it, then checks the active batch before deploying. It removes superseded SQLite files after the deployment succeeds and preserves HF Raw.

**Production SQLite:** FRT calls `frt/build_serving_db.py` directly. This selects the Gemini compact-web-v2 v3 format and uses the pinned FR encoder with the verified nationwide checkpoint as its input. The publisher validates the resulting single SQLite before activation.

**Updating FR in FRT:** update `fr_core_sha` and `fr_web_sha` in `config.json` to a reviewed FR commit, verify `offline_verify` (`frt/tests`, `frt/test_adapter.py`, `frt/test_workflow_parity.py`, and FR core tests), then run normally.
