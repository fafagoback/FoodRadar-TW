import {createDbWorker} from 'sql.js-httpvfs';
window.runCase=async function(test){
 const start=performance.now(), reports=[];
 for(const part of test.parts){
  const worker=await createDbWorker([{from:"inline",config:{serverMode:"chunked",requestChunkSize:4096,databaseLengthBytes:part.size,serverChunkSize:20*1024*1024,urlPrefix:location.origin+"/static/"+part.region+"/db.",suffixLength:3}}],location.origin+"/sqlite.worker.js",location.origin+"/sql-wasm.wasm");
  try {
   const cold0=performance.now();
   const count=(await worker.db.exec(part.sql[0]))[0].values[0][0];
   const rows=(await worker.db.exec(part.sql[1]))[0]?.values||[];
   const coldMs=performance.now()-cold0;
   if(JSON.stringify([count,rows])!==JSON.stringify(part.expected))throw Error("query mismatch "+part.region+" "+test.kind);
   const coldBytes=await worker.worker.bytesRead;
   const warm0=performance.now();
   await worker.db.exec(part.sql[0]); await worker.db.exec(part.sql[1]);
   reports.push({region:part.region,coldMs,warmMs:performance.now()-warm0,coldBytes,warmBytes:(await worker.worker.bytesRead)-coldBytes});
  } finally {worker.release();}
 }
 return {label:test.label,point:test.point,kind:test.kind,elapsed_ms:performance.now()-start,parts:reports};
};
