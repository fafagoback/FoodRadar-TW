"""Offline regression: the persisted upload archive contains exact chunks."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"sql-serving"))
from publish import SOURCE_COLUMNS,load_prepared,raw_chunk_payload

class PreparedSpoolTest(unittest.TestCase):
    def test_roundtrip_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);spool=root/"spool";spool.mkdir()
            names={"FRT_"+t for t in SOURCE_COLUMNS}|{"FRT_geo_scope","FRT_delivery_scope","FRT_search_store","FRT_search_text","FRT_search_time"}
            tables={name:{"chunks":0,"rows":0,"sha256":[]} for name in names}
            table="FRT_relational_stores";folder=spool/table;folder.mkdir()
            data=b'[{"id":1}]';chunk=folder/"00000.json";chunk.write_bytes(data)
            tables[table]={"chunks":1,"rows":1,"sha256":[hashlib.sha256(data).hexdigest()]}
            manifest={"batch":"20261208063000","sha256":"a"*64,"tables":tables}
            (root/"manifest.json").write_text(json.dumps(manifest))
            gen,actual=load_prepared(spool)
            self.assertEqual(gen,"20261208063000_"+"a"*16)
            self.assertEqual(actual,manifest)
            self.assertTrue(all((spool/name).is_dir() for name in names))
            chunk.write_bytes(b'[]')
            with self.assertRaisesRegex(ValueError,"checksum mismatch"):load_prepared(spool)

    def test_raw_chunk_payload(self):
        raw='[{"name":"繁體中文","payload":"\\\\x12","n":1}]'
        meta={'table':'FRT_dictionary','chunk':0,'sha256':'a'*64}
        self.assertEqual(json.loads(raw_chunk_payload(meta,raw)),{**meta,'rows':json.loads(raw)})
        with self.assertRaises(ValueError):raw_chunk_payload(meta,'{}')

    def test_workflow_gates_upload(self):
        workflow=(Path(__file__).resolve().parents[2]/".github/workflows/crawl.yml").read_text()
        self.assertEqual(workflow.count("name: frt-sql-staging"),1)
        self.assertNotIn("name: frt-db16-state",workflow)
        self.assertLess(workflow.index("--prepare-only"),workflow.index("name: frt-sql-staging"))
        self.assertLess(workflow.index("name: frt-sql-staging"),workflow.index("--publish-staging"))
        self.assertIn("if-no-files-found: error",workflow[workflow.index("name: frt-sql-staging"):workflow.index("--publish-staging")])

if __name__=="__main__":unittest.main()
