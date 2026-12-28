from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(r"monsterport\.com|monsterport-discount-|foodradar-tw-archive", re.I)
SCAN_TARGETS = [
    ROOT / "config.json",
    ROOT / "web",
    ROOT / ".github" / "workflows",
    ROOT / "frt" / "cf-static",
    ROOT / "frt" / "prepare_web.py",
    ROOT / "frt" / "sql-serving" / "cleanup.py",
    ROOT / "src" / "hf_storage.py",
    ROOT / "src" / "hf_bucket_archive.py",
    ROOT / "src" / "fr_db" / "serving_release.py",
]


class TestRepoPrivacyGuard(unittest.TestCase):
    def test_no_hardcoded_domains_or_bucket_ids(self):
        hits = []
        for target in SCAN_TARGETS:
            paths = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file())
            for p in paths:
                if p.suffix.lower() in {".png", ".ico", ".svg", ".gz", ".zst"}:
                    continue
                text = p.read_text(encoding="utf-8", errors="ignore")
                if FORBIDDEN.search(text):
                    hits.append(str(p.relative_to(ROOT)))
        self.assertEqual(hits, [], f"Forbidden hardcoded domain/bucket identifier found in: {hits}")


if __name__ == "__main__":
    unittest.main()
