// The app's automatic install waits for the secretary to be idle, however long, and says when it starts waiting.
//   HOME=<private folder> node installer_wait_idle.js
"use strict";
const fs=require("fs"),http=require("http"),path=require("path"),assert=require("assert");
const installer=require(path.join(__dirname,"..","..","packaging","npm","bin","attention.js"));
const runtime=path.join(process.env.HOME,".attention","runtime");
fs.mkdirSync(runtime,{recursive:true,mode:0o700});
let busyFor=2,asked=0;
const server=http.createServer((request,response)=>{
  const send=body=>{response.setHeader("content-type","application/json");response.end(JSON.stringify(body));};
  if(request.url==="/v1/identity")return send({pid:4242,boot_id:"boot"});
  if(request.url==="/v1/terminals"){asked++;return send({terminals:[{key:"secretary",open:true,idle:asked>busyFor}]});}
  if(request.url==="/v1/status")return send({runs:[]});
  response.statusCode=404;response.end();
});
server.listen(0,"127.0.0.1",async()=>{
  try{
    const origin=`http://127.0.0.1:${server.address().port}`;
    fs.writeFileSync(path.join(runtime,"endpoint.json"),JSON.stringify({origin,ui_capability:"x".repeat(40),boot_id:"boot",pid:4242,process_identity:"p"}),{mode:0o600});
    let waits=0;
    await installer.waitUntilIdle(Infinity,()=>waits++);
    assert.equal(waits,1,"says once that it is waiting");
    assert.equal(asked,busyFor+1,"stops waiting as soon as the secretary is idle");
    fs.rmSync(path.join(runtime,"endpoint.json"));
    await assert.rejects(installer.waitUntilIdle(Infinity),/not installing/);   // the user quit meanwhile
    console.log("automatic install: waits for idle, says so once, never installs once the background is gone");
  }catch(error){console.error(error);process.exitCode=1;}finally{server.close();}
});
