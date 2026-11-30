const fs=require('fs'),assert=require('assert'),http=require('http'),path=require('path'),os=require('os');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
 const folder=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'attention-endpoint-test-'))),file=path.join(folder,'endpoint.json');
 const body={origin:'http://127.0.0.1:8765',ui_capability:'x'.repeat(40),boot_id:'fixture',pid:process.pid,process_identity:'fixture'};
 try{
  fs.writeFileSync(file,JSON.stringify(body),{mode:0o600});assert.equal(installer.readEndpoint(file).boot_id,'fixture');
  for(const origin of ['https://remote.example','http://127.0.0.1.evil.example:80','http://127.0.0.1:8765/path','http://token@127.0.0.1:8765','http://127.0.0.1:8765#fragment']){
   fs.writeFileSync(file,JSON.stringify({...body,origin}));assert.throws(()=>installer.readEndpoint(file));
  }
  fs.writeFileSync(file,JSON.stringify(body));fs.chmodSync(file,0o644);assert.throws(()=>installer.readEndpoint(file));fs.chmodSync(file,0o600);
  const link=path.join(folder,'link');fs.symlinkSync(file,link);assert.throws(()=>installer.readEndpoint(link));
  console.log('installer endpoint: private owner, no symlink, strict loopback origin');
 }finally{fs.rmSync(folder,{recursive:true,force:true});}
 const server=http.createServer((req,res)=>{res.writeHead(302,{Location:'https://example.com'});res.end();});
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 try{await assert.rejects(installer.localGet({...body,origin:`http://127.0.0.1:${server.address().port}`},'/v1/identity'),/unavailable/);}
 finally{server.closeAllConnections();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
