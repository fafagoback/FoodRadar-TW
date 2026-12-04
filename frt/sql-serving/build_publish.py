"""Called by the existing FRT DB16 job for every verified source batch."""
import json,os,re,subprocess,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
def run(*args,cwd=None):
    subprocess.run(args,cwd=cwd,check=True)
def main():
    config=json.loads((ROOT/'config.json').read_text())
    s=config.get('sql_serving') or {}
    if s.get('enabled') is not True:
        raise RuntimeError('SQL cutover not enabled; refusing to publish State without SQL')
    src=Path(sys.argv[1]).resolve()
    if not src.is_dir():raise ValueError('Production SQL publisher requires native rows, not SQLite')
    sha=config['fr_reader_sha']
    if not re.fullmatch(r'[a-f0-9]{40}',sha):raise ValueError('Unpinned FR reader')
    with tempfile.TemporaryDirectory(prefix='frt-sql-build-') as temp:
        core=Path(temp)/'core';out=Path(temp)/'projection';out.mkdir()
        run('git','init','-q',str(core))
        run('git','-C',str(core),'fetch','-q','--depth=1','https://github.com/fafagoback/FoodRadar.git',sha)
        run('git','-C',str(core),'checkout','-q','--detach','FETCH_HEAD')
        if subprocess.check_output(['git','-C',str(core),'rev-parse','HEAD'],text=True).strip()!=sha:raise ValueError('Reader SHA mismatch')
        (core/'package.json').write_text('{"type":"module","private":true}')
        run('npm','install','--no-save','--ignore-scripts','fzstd@0.1.1','@msgpack/msgpack@3.1.3',cwd=core)
        (core/'web/vendor').mkdir(exist_ok=True)
        (core/'web/vendor/catalog-codecs.mjs').write_text('export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";\n')
        run('node','--max-old-space-size=4096',str(ROOT/'frt/sql-serving/project.mjs'),str(src),str(core),str(out))
        converted=Path(temp)/'native-sql'
        run(sys.executable,str(ROOT/'frt/sql-serving/sql_native_layout.py'),str(src),str(converted))
        run(sys.executable,str(ROOT/'frt/sql-serving/publish.py'),str(converted),str(out))
        report=ROOT/'data/frt-release/sql-publish-report.json';report.parent.mkdir(parents=True,exist_ok=True)
        report.write_bytes((out/'sql-publish-report.json').read_bytes())
if __name__=='__main__':main()
