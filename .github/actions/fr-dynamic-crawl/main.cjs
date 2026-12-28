const {spawn}=require('node:child_process');
const index=process.env.INPUT_INDEX,phase=process.env.INPUT_PHASE;
if (phase==='wait-retry') { require('./wait_retry.cjs'); return; }
if (!/^\d+$/.test(index||'') || !['crawl','db','db-precheck','load-pool','pool-crawl','pool-db'].includes(phase)) throw Error('Invalid worker inputs');
const coordinator=phase.startsWith('pool-');
const utility=phase==='load-pool';
const env={...process.env};
if(env.FR_RUNNER_POOL_REPLACEMENT==='1' && !coordinator && !utility && !/^[1-9]\d*$/.test(env.FR_RUNNER_POOL_GENERATION||'')) throw Error('Missing Runner generation');
if (env.FR_QUEUE_BACKEND==='runner' && !coordinator && !utility) env.FR_RUNNER_POOL_WORKER=String(phase==='crawl'?Number(index)+1:Number(index));
if (coordinator) env.PYTHONPATH='src'+(env.PYTHONPATH?':'+env.PYTHONPATH:'');
if (phase==='db-precheck') env.PYTHONPATH='src:src/fr_db'+(env.PYTHONPATH?':'+env.PYTHONPATH:'');
let args;
if (coordinator) args=['-m','runner_pool.service','--phase',phase.slice(5),'--pool',env.FR_RUNNER_POOL_FILE||'data/pool.sqlite'];
else if (phase==='db-precheck') args=['-m','runner_pool.precheck_db','--plan','data/frt-input/frt-db-plan.json','--index',index];
else if (phase==='load-pool') {
  args=['scripts/load_runner_pool.py','--phase',env.FR_LOAD_POOL_PHASE||'db','--output',env.FR_LOAD_POOL_OUTPUT||'data/pool.sqlite'];
  if (env.FR_LOAD_POOL_WAVE) args.push('--wave',env.FR_LOAD_POOL_WAVE);
  if (env.FR_LOAD_POOL_SOURCE_RUN) args.push('--source-run',env.FR_LOAD_POOL_SOURCE_RUN);
  if (env.FR_LOAD_POOL_KIND) args.push('--kind',env.FR_LOAD_POOL_KIND);
  if (env.FR_LOAD_POOL_OPTIONAL==='1') args.push('--optional');
  if (env.FR_LOAD_POOL_FALLBACK_SOURCE) args.push('--fallback-source',env.FR_LOAD_POOL_FALLBACK_SOURCE);
} else if (phase==='crawl') args=['src/batch_crawl.py','live','--index',index,'--discovery-file','data/discovery/worker-roster.json.zst'];
else args=['src/fr_db/db_worker.py','live','--index',index,'--plan','data/frt-input/frt-db-plan.json'];
const child=spawn('python',args,{cwd:process.env.GITHUB_WORKSPACE,stdio:'inherit',env,detached:process.platform!=='win32'});
let stopping=false,killTimer;
function terminate(signal){
  if(!child.pid)return;
  try{if(process.platform==='win32')child.kill(signal);else process.kill(-child.pid,signal);}catch(e){if(e.code!=='ESRCH')throw e;}
}
function cancel(){
  if(stopping)return;
  stopping=true;
  // Do not let a Python executor wait for remaining crawl or upload work.
  terminate('SIGTERM');
  killTimer=setTimeout(()=>{terminate('SIGKILL');process.exit(130);},1500);
}
process.on('SIGINT',cancel);
process.on('SIGTERM',cancel);
child.on('error',error=>{console.error(error.message);process.exitCode=1;});
child.on('exit',(code,signal)=>{
  clearTimeout(killTimer);
  if(stopping){terminate('SIGKILL');process.exitCode=130;}
  else process.exitCode=code===null?1:code;
});
