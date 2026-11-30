"""Executable proof that FRT keeps FR's 01/02/03 processing aligned."""
import copy
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "frt/.upstream-workflows"


def load(filename, upstream=False):
    path = (UPSTREAM if upstream else ROOT / ".github/workflows") / filename
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def normalize_common(value):
    if isinstance(value, str):
        value = value.replace("FRT 01｜全台資料爬取與更新", "FoodRadar 01｜資料爬取與更新")
        value = value.replace("FRT 02｜網站部署", "FoodRadar 02｜網站部署")
        value = value.replace("FRT 03｜儲存空間清理", "FoodRadar 03｜儲存空間清理")
        value = value.replace("## FRT 01 成功：15 台探索 → ", "## FR 01 成功：")
        value = value.replace("## FRT 01", "## FR 01")
        value = value.replace("Foodradar-TW/resolve/main/", "FoodRadar/resolve/main/")
        value = value.replace("frt-hf-sqlite-", "fr-hf-sqlite-")
        return value
    if isinstance(value, dict):
        return {k: normalize_common(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_common(v) for v in value]
    return value


def strip_bootstrap_and_depth(job):
    job = copy.deepcopy(job)
    job["steps"] = [
        s for s in job["steps"]
        if s.get("name") != "使用唯一 FR 核心程式"
    ]
    for step in job["steps"]:
        if step.get("name") == "取得程式碼" or step.get("uses") == "actions/checkout@v4":
            if step.get("with", {}).get("fetch-depth") == "1":
                step["with"]["fetch-depth"] = "0"
            elif step.get("with", {}).get("fetch-depth") == 1:
                step["with"]["fetch-depth"] = 0
    return job


class WorkflowParity(unittest.TestCase):
    def test_exactly_three_production_workflows(self):
        names = sorted(p.name for p in (ROOT / ".github/workflows").glob("*.yml"))
        self.assertEqual(names, ["crawl.yml", "fr-retention.yml", "pages.yml"])

    def test_01_crawl_keeps_fr_pipeline_with_ue_discovery_only(self):
        upstream = load("crawl.yml", upstream=True)["jobs"]
        frt = load("crawl.yml")["jobs"]
        self.assertEqual(set(frt) - set(upstream), {"discovery_plan", "national_discovery_workers"})
        self.assertEqual(set(upstream) - set(frt), set())

        # Downstream crawl, ingest, report, db_plan, db_workers, db_merge, final_gate
        for name in (
            "crawl_shard",
            "plan_recovery",
            "recover_shard",
            "ingest",
            "report",
            "db_workers",
            "db_recovery_plan",
            "db_recovery_workers",
            "final_gate",
        ):
            self.assertEqual(
                normalize_common(strip_bootstrap_and_depth(frt[name])),
                upstream[name],
                f"FRT {name} diverges from canonical FR",
            )

        # db_plan adds only frt/test_adapter.py to the compatibility check step
        db_plan = strip_bootstrap_and_depth(frt["db_plan"])
        for step in db_plan["steps"]:
            if step.get("name") == "每批 DB 前驗證跨店共用與未來 State 相容性":
                self.assertIn("frt -p 'test_adapter.py'", step["run"])
                step["run"] = step["run"].replace("python -m unittest discover -s frt -p 'test_adapter.py' -v\n", "")
        self.assertEqual(db_plan, upstream["db_plan"])

        # db_merge allows extra timeout for 50k+ nationwide stores, steps stay identical
        db_merge = strip_bootstrap_and_depth(frt["db_merge"])
        self.assertGreaterEqual(int(db_merge["timeout-minutes"]), int(upstream["db_merge"]["timeout-minutes"]))
        db_merge["timeout-minutes"] = upstream["db_merge"]["timeout-minutes"]
        self.assertEqual(db_merge, upstream["db_merge"])

        # discover_once swaps single-point scan for 15-way merge -> same dynamic_crawl.py init
        disc = strip_bootstrap_and_depth(frt["discover_once"])
        disc.pop("needs", None)
        disc["name"] = upstream["discover_once"]["name"]
        originals = upstream["discover_once"]["steps"]
        scan_index = next(i for i, s in enumerate(originals) if s.get("name") == "掃描設定座標並儲存原始 HTTP")
        added = {
            "取得原 UE 全台點位計畫",
            "取得15台的原始 Feed 與店家清單",
            "合併全部掃描點，按店家 UUID 去重並輸出 FR 原生格式",
        }
        steps = [s for s in disc["steps"] if s.get("name") not in added]
        steps.insert(scan_index, originals[scan_index])
        disc["steps"] = steps
        self.assertEqual(disc, upstream["discover_once"])

    def test_02_and_03_match_canonical_fr(self):
        # 02 pages.yml
        up_pages = load("pages.yml", upstream=True)
        frt_pages = load("pages.yml")
        self.assertNotIn("workflow_run", frt_pages["on"])
        self.assertEqual(frt_pages["on"]["workflow_dispatch"], up_pages["on"]["workflow_dispatch"])
        self.assertEqual(frt_pages["permissions"], up_pages["permissions"])
        self.assertIn("source_run_id", frt_pages["on"]["workflow_dispatch"]["inputs"])
        self.assertNotIn(".github/workflows/pages.yml", frt_pages["on"]["push"]["paths"])
        self.assertIn("gh workflow run pages.yml", str(load("crawl.yml")["jobs"]["final_gate"]))
        self.assertIn("gh workflow run fr-retention.yml", str(frt_pages["jobs"]["release"]))
        frt_rel = copy.deepcopy(frt_pages["jobs"]["release"])
        up_rel = copy.deepcopy(up_pages["jobs"]["release"])
        # Remove FRT's prepare_web.py step and explicit empty-DB guard before comparing
        frt_rel["steps"] = [
            s for s in frt_rel["steps"]
            if s.get("name") != "取得同版 FR 網站並加入 FRT 座標篩選"
        ]
        for step in frt_rel["steps"]:
            if step.get("name") == "讀取正式 DB 指標並設定網站版本":
                # FRT alone supports a public site shell before its first
                # national SQLite batch exists. Preserve this intentional
                # behavior rather than testing for a misleading exact match.
                script = step["run"]
                self.assertIn("from urllib.error import HTTPError", script)
                self.assertIn("window.FRT_DATA_PENDING = true", script)
                self.assertIn('e.code != 404 or os.environ.get("EXPECTED_BATCH")', script)
                self.assertIn('meta.get("format") != "foodradar-relational-overlay-v9"', script)
                self.assertIn('if expected and batch != expected:', script)
                self.assertIn('python scripts/build_sqlite_site_version.py --batch "$batch"', script)
                canonical = next(
                    item for item in up_rel["steps"]
                    if item.get("name") == "讀取正式 DB 指標並設定網站版本"
                )
                self.assertEqual(step.get("env"), canonical.get("env"))
                step["run"] = canonical["run"]
        self.assertEqual(normalize_common(frt_rel), up_rel)

        # 03 fr-retention.yml
        up_ret = load("fr-retention.yml", upstream=True)
        frt_ret = load("fr-retention.yml")
        self.assertNotIn("workflow_run", frt_ret["on"])
        self.assertEqual(frt_ret["on"]["workflow_dispatch"], up_ret["on"]["workflow_dispatch"])
        self.assertEqual(frt_ret["permissions"], up_ret["permissions"])
        self.assertIn("source_run_id", frt_ret["on"]["workflow_dispatch"]["inputs"])
        self.assertEqual(
            normalize_common(strip_bootstrap_and_depth(frt_ret["jobs"]["cleanup"])),
            up_ret["jobs"]["cleanup"],
        )


if __name__ == "__main__":
    unittest.main()
