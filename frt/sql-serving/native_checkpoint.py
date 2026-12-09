"""Failure-only DB16 native checkpoint. Never activates a release by itself."""
import hashlib,json,re
from pathlib import Path
from publish import SOURCE_COLUMNS,filehash

FILES=('state-draft.json','native-report.json','db16-report.json','rows/manifest.json')

def mark_ready(root):
    root=Path(root)
    pending=root/'ready.json.tmp'
    pending.write_text(json.dumps({name:filehash(root/name) for name in FILES},sort_keys=True))
    pending.replace(root/'ready.json')

def verify(root):
    root=Path(root)
    ready=json.loads((root/'ready.json').read_text())
    if set(ready)!=set(FILES) or any(filehash(root/name)!=ready[name] for name in FILES):
        raise ValueError('Native checkpoint metadata checksum mismatch')
    native=root/'rows'
    manifest=json.loads((native/'manifest.json').read_text())
    report=json.loads((root/'native-report.json').read_text())
    saved=json.loads((root/'state-draft.json').read_text())
    receipt=saved['receipt'];batch=report['batch'];counts=report['counts']
    if (manifest.get('format')!='frt-native-transient-msgpack-v1'
        or set(manifest['tables'])!=set(SOURCE_COLUMNS)
        or any(report.get(k)!=v for k,v in manifest.items())
        or not re.fullmatch(r'\d{14}',batch) or receipt['batch_id']!=batch
        or saved['counts']!=counts or not re.fullmatch(r'\d+',receipt['source_run_id'])):
        raise ValueError('Native checkpoint identity mismatch')
    identity=hashlib.sha256()
    for name,spec in sorted(manifest['tables'].items()):
        digest=filehash(native/(name+'.jsonl'))
        if digest!=spec['sha256']:raise ValueError('Native checkpoint row checksum mismatch '+name)
        identity.update(name.encode()+b'\0'+bytes.fromhex(digest))
        if 'payload' in SOURCE_COLUMNS[name]:
            p=native/(name+'.bin')
            digest=filehash(p)
            if digest!=spec['payload_sha256'] or p.stat().st_size!=spec['payload_bytes']:
                raise ValueError('Native checkpoint payload checksum mismatch '+name)
            identity.update(bytes.fromhex(digest))
    search=native/'search.jsonl';spec=manifest['search_rows']
    if (identity.hexdigest()!=manifest['sha256'] or filehash(search)!=spec['sha256']
        or search.stat().st_size!=spec['bytes'] or spec['products']!=counts['searchable_links']
        or manifest['tables']['relational_stores']['rows']!=counts['stores']):
        raise ValueError('Native checkpoint inventory mismatch')
    for name in ('pack','index'):
        entry=receipt['state'][name]
        expected=f"State/versions/{batch}/{receipt['source_run_id']}/"+('stores.pack.zst' if name=='pack' else 'stores.index.json.zst')
        if entry['path']!=expected or not re.fullmatch(r'[a-f0-9]{64}',entry['sha256']) or type(entry['bytes']) is not int or entry['bytes']<=0:
            raise ValueError('Native checkpoint State identity mismatch')
    return report,saved
