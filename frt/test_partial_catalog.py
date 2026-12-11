"""FRT-only bounded catalog and lifecycle regressions (no live network)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from catalog_complete import capture_catalog

class Response:
    status_code = 200
    headers = {}
    def __init__(self, items, more, nxt):
        self.obj = {"status":"success","data":{"catalog":[{"payload":{"standardItemsPayload":{"catalogItems":[{"uuid":i} for i in items]}}}] if items else None,"pagingInfo":{"hasMore":more,"offset":nxt}}}
    def json(self): return self.obj

class PartialCatalogTests(unittest.TestCase):
    def test_leaf_boundary_and_other_category(self):
        calls = []
        class Session:
            def post(self, url, json, headers, timeout):
                off = json["pagingInfo"]["offset"]
                section = (json["storeFilters"]["sectionUuids"] or [None])[0]
                calls.append((section,off))
                assert off <= 1000
                if section is None: return Response(["probe"],False,None)
                if section == "leaf": return Response(["p"+str(off)],True,1000 if off==0 else 1060)
                return Response(["other"],False,None)
        base={"aisles":{"s":[{"catalogSectionUUID":"leaf"},{"catalogSectionUUID":"other"}]}}
        with tempfile.TemporaryDirectory() as tmp, patch("catalog_complete.global_limiter.wait"), patch("catalog_complete.global_limiter.record_success"):
            result=capture_catalog(Session(),"store",base,Path(tmp),{},lambda *args:None,probe_first=True)
        self.assertFalse(result["catalog_complete"])
        self.assertTrue(result["catalog_partial"])
        self.assertEqual(set(result["catalog_partial_reasons"]),{"deep_offset_boundary","whole_store_sku_union"})
        self.assertEqual(result["catalog_unique_skus"],4)
        self.assertIn(("leaf",1000),calls)
        self.assertIn(("other",0),calls)

if __name__=="__main__": unittest.main()
