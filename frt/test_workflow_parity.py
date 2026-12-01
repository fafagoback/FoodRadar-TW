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
        maintenance = "reset-obsolete-db.yml"
        if maintenance in names:
            reset = load(maintenance)
            self.assertEqual(set(reset["on"]), {"push"})
            self.assertEqual(reset["on"]["push"]["branches"], ["main"])
            self.assertEqual(reset["on"]["push"]["paths"], [".github/workflows/" + maintenance])
            self.assertEqual(set(reset["jobs"]), {"reset"})
            self.assertEqual(reset["jobs"]["reset"]["if"],
                             "${{ github.event.head_commit.message == 'FRT_RESET_OBSOLETE_DB_20261201' }}")
            names.remove(maintenance)
        self.assertEqual(names, ["build-db.yml", "crawl.yml", "fr-retention.yml", "pages.yml"])

    def test_01_crawl_keeps_fr_pipeline_with_ue_discovery_only(self):
        upstream = load("crawl.yml", upstream=True)["jobs"]
        crawl = load("crawl.yml")
        build = load("build-db.yml")
        self.assertEqual(build["on"]["workflow_run"]["workflows"], [crawl["name"]])
        self.assertNotIn("db_workers", crawl["jobs"])
        self.assertNotIn("crawl_shard", build["jobs"])
        self.assertIn("fr-db-source", str(build["jobs"]["db_plan"]))
        frt = {**crawl["jobs"], **build["jobs"]}
        frt.pop("raw_gate")
        self.assertEqual(set(frt) - set(upstream), {"discovery_plan", "national_discovery_workers", "resume_finalizers", "resume_gaps_plan", "resume_gaps_workers"})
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
        ):
            self.assertEqual(
                normalize_common(strip_bootstrap_and_depth(frt[name])),
                upstream[name],
                f"FRT {name} diverges from canonical FR",
            )

        self.assertIn("github.event.workflow_run.id", str(frt["db_plan"]))
        self.assertIn("scripts/db_stage_hf.py", str(frt["db_plan"]))
        self.assertIn("scripts/db_stage_plan.py", str(frt["db_plan"]))

        # FRT continuation is a narrowly-scoped extra entry to the very same
        # stage-17 publisher. It must not replace the canonical DB steps.
        resume = frt["resume_finalizers"]
        self.assertEqual(resume["strategy"]["max-parallel"], "15")
        self.assertIn("46377612279", resume["if"])
        self.assertIn("FR_DB_RESUME_RUN", resume["env"])
        self.assertIn("actions/download-artifact@v4", str(resume))
        self.assertNotIn("db_stage_worker.py worker", str(resume))
        self.assertIn("db_stage_worker.py finalize", str(resume))

        gaps = frt["resume_gaps_workers"]
        self.assertEqual(gaps["strategy"]["max-parallel"], "15")
        self.assertEqual(gaps["env"]["FR_DB_RESUME_RUN"], "46377612279")
        self.assertEqual(gaps["env"]["FR_DB_WAVE"], "2")
        self.assertIn("db_stage_worker.py worker", str(gaps))
        self.assertIn("db_stage_worker.py finalize", str(gaps))
        self.assertIn("pool.requeue()", str(frt["resume_gaps_plan"]))
        self.assertNotIn("batch_crawl.py", str(gaps))

        db_merge = strip_bootstrap_and_depth(frt["db_merge"])
        up_merge = upstream["db_merge"]
        self.assertGreaterEqual(int(db_merge["timeout-minutes"]), int(up_merge["timeout-minutes"]))
        db_merge["timeout-minutes"] = up_merge["timeout-minutes"]
        self.assertIn("resume_finalizers", db_merge["needs"])
        db_merge["needs"].remove("resume_finalizers")
        self.assertIn("resume_gaps_workers", db_merge["needs"])
        db_merge["needs"].remove("resume_gaps_plan")
        db_merge["needs"].remove("resume_gaps_workers")
        self.assertIn("needs.resume_finalizers.result == 'success'", db_merge["if"])
        db_merge["if"] = up_merge["if"]
        self.assertIn("FR_DB_RESUME_RUN", db_merge["env"])
        db_merge["env"] = copy.deepcopy(up_merge["env"])
        added = {
            "接續舊 Run｜讀取既有 DB 名冊，不重新建立任務池",
            "接續舊 Run｜讀取原本 15 台完整 DB Artifact",
        }
        self.assertEqual(len([step for step in db_merge["steps"]
                              if step.get("name") in added]), 2)
        db_merge["steps"] = [step for step in db_merge["steps"]
                             if step.get("name") not in added]
        for step in db_merge["steps"]:
            if step.get("uses") == "actions/download-artifact@v4":
                if "if" in step and "FRT_DB_RESUME_" in step["if"]:
                    step["if"] = "${{ inputs.mode != 'rebuild_db' }}"
        previous_builder = "python scripts/build_compact_web_db.py"
        production_builder = "python frt/build_serving_db.py"
        canonical_step = next(step for step in up_merge["steps"]
                              if previous_builder in step.get("run", ""))
        builder_step = next(step for step in db_merge["steps"]
                            if production_builder in step.get("run", ""))
        expected_run = canonical_step["run"].replace(previous_builder, production_builder)
        self.assertEqual(builder_step["run"], expected_run.replace(" --defer-final-validation", ""))
        builder_step["run"] = canonical_step["run"]
        self.assertIn("data/relational-release.db", str(db_merge))
        self.assertNotIn("--activate", str(db_merge))
        self.assertIn("publish_relational_overlay_v9.py", str(load("pages.yml")["jobs"]["publish"]))

        gate = strip_bootstrap_and_depth(frt["final_gate"])
        up_gate = upstream["final_gate"]
        self.assertIn("resume_finalizers", gate["needs"])
        gate["needs"].remove("resume_finalizers")
        self.assertIn("resume_gaps_workers", gate["needs"])
        gate["needs"].remove("resume_gaps_plan")
        gate["needs"].remove("resume_gaps_workers")
        self.assertIn("FR_DB_RESUME_ONLY", gate["env"])
        self.assertIn("FR_DB_GAPS_ONLY", gate["env"])
        self.assertIn("DB_GAPS", gate["env"])
        self.assertIn("DB_RESUME", gate["env"])
        self.assertIn('DB_RESUME DB_MERGE', gate["steps"][0]["run"])
        self.assertIn("gh workflow run pages.yml", str(gate))
        gate["needs"] = copy.deepcopy(up_gate["needs"])
        gate["steps"][-1]["name"] = up_gate["steps"][-1]["name"]
        gate["name"] = up_gate["name"]
        gate["if"] = up_gate["if"]
        gate["env"] = copy.deepcopy(up_gate["env"])
        gate["steps"][0]["run"] = up_gate["steps"][0]["run"]
        self.assertEqual(normalize_common(gate), up_gate)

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
        self.assertEqual(set(frt_pages["on"]["workflow_dispatch"]["inputs"]), {"source_run_id"})
        self.assertEqual(frt_pages["permissions"], up_pages["permissions"])
        self.assertIn("source_run_id", frt_pages["on"]["workflow_dispatch"]["inputs"])
        self.assertNotIn(".github/workflows/pages.yml", frt_pages["on"]["push"]["paths"])
        self.assertIn("gh workflow run pages.yml", str(load("build-db.yml")["jobs"]["final_gate"]))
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
        for step, canonical in zip(frt_rel["steps"], up_rel["steps"], strict=True):
            if ".github/workflows/build-db.yml" in step.get("run", ""):
                step["run"] = step["run"].replace(".github/workflows/build-db.yml", ".github/workflows/crawl.yml")
            if step.get("name") in {"等待獨立 02 成功結束", "取得 02 SQLite 與批次"}:
                step["name"] = canonical["name"]
        self.assertEqual(frt_rel.pop("needs"), ["publish"])
        self.assertIn("needs.publish.result", frt_rel.pop("if"))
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
