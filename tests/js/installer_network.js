const assert=require('assert'),http=require('http'),path=require('path');
const {get,checkedUrl}=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
 for(const u of ['http://127.0.0.1.evil.test/a','http://localhost/a','https://token@example.com/a','https://example.com/a#secret'])assert.throws(()=>checkedUrl(u));
 const server=http.createServer((req,res)=>{
  if(req.url==='/loop'){res.writeHead(302,{Location:'/loop'});res.end();}
  else if(req.url==='/big')res.end('x'.repeat(10000));
  else if(req.url==='/slow'){ /* deliberately never respond */ }
  else res.end('{"ok":true}');
 });
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const base=`http://127.0.0.1:${server.address().port}`;
 try {
  assert.deepStrictEqual(await get(base+'/ok',true),{ok:true});
  await assert.rejects(get(base+'/loop',true),/redirect limit/);
  await assert.rejects(get(base+'/big',false,0,100),/too large/);
  await assert.rejects(get(base+'/slow',false,0,100,Date.now()+50),/deadline/);
  console.log('installer network: URL validation, relative redirect cap, byte cap, total timeout');
 } finally{server.closeAllConnections();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
