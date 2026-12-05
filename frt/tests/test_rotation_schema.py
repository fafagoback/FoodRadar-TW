"""Protect the two live catalog schemas and their exact retirement fences."""
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]/"sql-serving"

class RotationSchemaTests(unittest.TestCase):
    def test_db1_is_only_route_authority(self):
        s=(ROOT/"rotation-db1.sql").read_text()
        self.assertIn('public.frt_catalog_route_rpc()',s)
        self.assertIn('public.frt_catalog_switch_rpc(text,text,text,text)',s)
        self.assertIn('CREATE TABLE IF NOT EXISTS frt_publish_api."FRT_catalog_route"',s)
        self.assertIn("Switch now.",s)
        self.assertNotIn("unverified candidate route",s)
        self.assertIn("github_claims(token,'publish')",s)
        self.assertIn('REVOKE ALL ON frt_publish_api."FRT_catalog_route" FROM PUBLIC,anon',s)
    def test_both_retirement_gate_on_remote_route_and_oidc(self):
        for db in ("db1","db2"):
            with self.subTest(db=db):
                s=(ROOT/("rotation-"+db+".sql")).read_text()
                self.assertIn("github_claims(token,'retire')",s)
                self.assertIn("active route does not authorize local retirement",s)
                self.assertIn("local generation changed or still staging",s)
                self.assertIn("pg_advisory_xact_lock",s)
                self.assertIn("DROP TABLE frt_catalog.",s)
                self.assertIn('frt_catalog."FRT_release"',s)
                self.assertIn('frt_catalog."FRT_generation"',s)
                self.assertIn('retire_inactive_rpc(text,text,text,text)',s)
    def test_db2_private_peer_http_unexposed(self):
        s=(ROOT/"rotation-db2.sql").read_text()
        self.assertIn("private.http_request",s)
        self.assertIn("frt_catalog_route_rpc",s)
        self.assertIn("REVOKE ALL ON FUNCTION frt_publish_api.catalog_peer_rpc",s)
        self.assertNotIn("CREATE EXTENSION",s)
        self.assertNotIn("CREATE ROLE",s)
        self.assertNotIn("service_role_key",s)
if __name__=="__main__":unittest.main()
