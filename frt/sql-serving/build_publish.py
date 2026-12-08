"""Called by the existing FRT DB16 job for every verified source batch."""
import json,os,re,shutil,subprocess,sys,tempfile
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
    staging_env=os.environ.get('FRT_SQL_STAGING_DIR','').strip()
    staging=Path(staging_env).resolve() if staging_env else None
    prepare_only=os.environ.get('FRT_SQL_PREPARE_ONLY')=='1'
    if prepare_only and staging is None:raise ValueError('SQL staging directory required')
    if staging is not None:
        if staging.exists():shutil.rmtree(staging)
        staging.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='frt-sql-build-') as temp:
        core=Path(temp)/'core'
        work=staging if staging is not None and not prepare_only else Path(temp)
        out=work/'projection';out.mkdir(parents=True,exist_ok=True)
        run('git','init','-q',str(core))
        run('git','-C',str(core),'fetch','-q','--depth=1','https://github.com/fafagoback/FoodRadar.git',sha)
        run('git','-C',str(core),'checkout','-q','--detach','FETCH_HEAD')
        if subprocess.check_output(['git','-C',str(core),'rev-parse','HEAD'],text=True).strip()!=sha:raise ValueError('Reader SHA mismatch')
        (core/'package.json').write_text('{"type":"module","private":true}')
        run('npm','install','--no-save','--ignore-scripts','fzstd@0.1.1','@msgpack/msgpack@3.1.3',cwd=core)
        (core/'web/vendor').mkdir(exist_ok=True)
        (core/'web/vendor/catalog-codecs.mjs').write_text('export {decompress} from "fzstd"; export {decode} from "@msgpack/msgpack";\n')
        run('node','--max-old-space-size=4096',str(ROOT/'frt/sql-serving/project.mjs'),str(src),str(core),str(out))
        converted=work/'native-sql'
        run(sys.executable,str(ROOT/'frt/sql-serving/sql_native_layout.py'),str(src),str(converted))
        if prepare_only:
            run(sys.executable,str(ROOT/'frt/sql-serving/publish.py'),str(converted),str(out),'--prepare-spool',str(staging/'spool'))
            return
        run(sys.executable,str(ROOT/'frt/sql-serving/publish.py'),str(converted),str(out))
        report=ROOT/'data/frt-release/sql-publish-report.json';report.parent.mkdir(parents=True,exist_ok=True)
        report.write_bytes((out/'sql-publish-report.json').read_bytes())
if __name__=='__main__':main()
