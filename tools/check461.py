import json, tempfile
from pathlib import Path
from collections import Counter
from artifact_vault import download_and_unpack
out=Path('results')
out.mkdir()
for n,r in [(455,52486791374),(459,52675876485),(453,52395463055),(458,52623830347),(461,52849495102)]:
 with tempfile.TemporaryDirectory() as d:
  download_and_unpack(str(r),'fr-current-raw-metadata',Path(d),timeout=600)
  m=json.loads(next(Path(d).rglob('manifest.json')).read_bytes())
  print(n,m['batch_id'],m['successful_store_count'],m['failed_store_count'],Counter(k for s in m['stores'] for k in s.get('catalog_partial_reasons',[])),flush=True)
  records={s['store_uuid']:[s.get('success'),s.get('inactive'),s.get('catalog_partial_reasons'),len(s.get('catalog_response_paths') or [])] for s in m['stores']}
  (out/f'{n}.json').write_text(json.dumps(records))
