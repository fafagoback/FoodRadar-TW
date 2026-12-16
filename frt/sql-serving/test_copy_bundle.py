"""Offline checks for PostgreSQL COPY CSV serialization and the single ZIP."""
import csv
import io
import tempfile
import unittest
from pathlib import Path
from copy_bundle import TABLES, csv_field, csv_row, pg_array, write_bundle, load_bundle

class CopyBundleTest(unittest.TestCase):
    def test_scalar_and_arrays(self):
        self.assertEqual(csv_field(None),'')
        self.assertEqual(csv_field(''),'""')
        self.assertEqual(pg_array([1,None,'NULL','','a,b','a"b','a\\b']),
                         '{"1",NULL,"NULL","","a,b","a\\"b","a\\\\b"}')
        row={'a':'line\n"quote"','b':'\\x00ff','c':False}
        self.assertEqual(next(csv.reader(io.StringIO(csv_row(row,['a','b','c']).decode()))),
                         [row['a'],row['b'],'false'])
    def test_single_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'frt-sql.zip'
            gen='20261215063000_'+'a'*16
            m={'batch':'20261215063000','sha256':'a'*64,'stores':1,'products':0}
            tables=((t,[{'id':1}] if t=='FRT_relational_stores' else []) for t in sorted(TABLES))
            result=write_bundle(path,gen,m,tables)
            self.assertEqual(load_bundle(path),(gen,result))
            self.assertEqual(list(Path(tmp).iterdir()),[path])

if __name__=='__main__':
    unittest.main()
