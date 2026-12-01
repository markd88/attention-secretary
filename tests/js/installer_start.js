const fs=require('fs'),path=require('path'),assert=require('assert');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
  assert.equal(typeof installer.start,'function');
  const prior={boot_id:'old',pid:1};
  for(const failure of ['bootstrap','no-endpoint','wrong-boot','wrong-identity','open']) {
    let now=0,opened=0;
    const ops={run(cmd,args){if(cmd==='/usr/bin/open'){opened++;return {ok:failure!=='open'};}return {ok:failure!=='bootstrap',err:'5: misleading error'};},
      endpoint(){if(failure==='no-endpoint')throw Error('missing');return {boot_id:failure==='wrong-boot'?'old':'new',pid:2};},
      async identity(e){return {boot_id:failure==='wrong-identity'?'foreign':e.boot_id,pid:e.pid};},
      now:()=>now,delay:async ms=>{now+=ms;},timeout:1000};
    await assert.rejects(installer.start('/isolated/Attention.app',prior,ops));
    if(failure!=='open')assert.equal(opened,0);
  }
  let now=0,attempts=0,opened=0;
  await installer.start('/isolated/Attention.app',prior,{run(cmd,args){if(cmd==='/usr/bin/open')opened++;return {ok:true};},
    endpoint(){if(++attempts===1)throw Error('pending');return {boot_id:'new',pid:2};},async identity(e){return e;},
    now:()=>now,delay:async ms=>{now+=ms;},timeout:1000});
  assert.equal(opened,1);assert.equal(attempts,2);
  // launchd refuses the new job while the old one is still going away: retried, not a failed update
  let boots=0;now=0;
  await installer.start('/isolated/Attention.app',prior,{run(cmd,args){if(cmd==='/usr/bin/open')return {ok:true};return {ok:++boots>2,err:'Bootstrap failed: 5: Input/output error'};},
    endpoint(){return {boot_id:'new',pid:2};},async identity(e){return e;},now:()=>now,delay:async ms=>{now+=ms;},timeout:1000});
  assert.equal(boots,3);
  console.log('installer start: definite bootstrap, new boot and identity before UI, bounded wait, open errors');
})().catch(error=>{console.error(error);process.exitCode=1;});
