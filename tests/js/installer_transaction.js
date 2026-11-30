const fs=require('fs'),path=require('path'),os=require('os'),assert=require('assert');
const {replaceBundle}=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
 for(const failure of ['none','copy','verify','move-old','promote','start']){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-update-test-'));
  const fresh=path.join(dir,'fresh.app'),target=path.join(dir,'Attention.app'),backup=path.join(dir,'old.app');
  fs.mkdirSync(fresh);fs.writeFileSync(path.join(fresh,'version'),'new');fs.mkdirSync(target);fs.writeFileSync(path.join(target,'version'),'old');
  let failed=false;const journals=[];
  const fail=name=>{if(!failed && failure===name){failed=true;throw Error(name);}};
  const ops={journal:s=>journals.push(s.phase),copy(s,d){fail('copy');fs.cpSync(s,d,{recursive:true});},verify(){fail('verify');},move(s,d){if(s===target)fail('move-old');if(s.includes('staging'))fail('promote');fs.renameSync(s,d);},async start(){fail('start');},async stop(){}};
  try{
   if(failure==='none'){await replaceBundle(fresh,target,backup,ops);assert.equal(fs.readFileSync(path.join(target,'version'),'utf8'),'new');assert.equal(fs.readFileSync(path.join(backup,'version'),'utf8'),'old');}
   else{await assert.rejects(replaceBundle(fresh,target,backup,ops));assert.equal(fs.readFileSync(path.join(target,'version'),'utf8'),'old');assert.equal(journals.at(-1),'recovered');}
  } finally{fs.rmSync(dir,{recursive:true,force:true});}
 }
 console.log('installer transaction: copy, verify, backup, promote, start failures preserve old bundle');
 // The original bundle/service must remain untouched until staged validation has passed.
 for(const failure of ['copy','verify','compatible','stop']) {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-order-test-'));
  const fresh=path.join(dir,'fresh.app'),target=path.join(dir,'Attention.app'),backup=path.join(dir,'old.app');
  fs.mkdirSync(fresh);fs.mkdirSync(target);fs.writeFileSync(path.join(target,'version'),'old');
  const order=[];
  const action=name=>{order.push(name);if(name===failure)throw Error(name);};
  const ops={journal:s=>order.push('phase:'+s.phase),copy(s,d){action('copy');fs.cpSync(s,d,{recursive:true});},verify(){action('verify');},compatible(){action('compatible');},
   async beforeReplace(){action('stop');},move(s,d){action('move');fs.renameSync(s,d);},async start(){action('start');},async stop(){}};
  try {
   await assert.rejects(replaceBundle(fresh,target,backup,ops));
   assert.equal(order[0],'phase:preparing');
   assert.equal(fs.readFileSync(path.join(target,'version'),'utf8'),'old');
   assert(!order.includes('move'));
   if(failure!=='stop')assert(!order.includes('stop'));
  } finally {fs.rmSync(dir,{recursive:true,force:true});}
 }
 // If the old service stopped but rename failed, restart the original before claiming recovery.
 {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-restart-test-'));
  const fresh=path.join(dir,'fresh.app'),target=path.join(dir,'Attention.app'),backup=path.join(dir,'old.app');
  fs.mkdirSync(fresh);fs.mkdirSync(target);let restarts=0,stopped=false;
  try {
   await assert.rejects(replaceBundle(fresh,target,backup,{journal(){},copy(s,d){fs.cpSync(s,d,{recursive:true});},verify(){},
    async beforeReplace(){stopped=true;},move(){throw Error('rename failed');},async start(app){assert.equal(app,target);restarts++;}}));
   assert(stopped);assert.equal(restarts,1);assert(fs.existsSync(target));
  } finally {fs.rmSync(dir,{recursive:true,force:true});}
 }
 console.log('staging validated before original service stops; pre-copy journal persisted; unmoved service restored');
 // Promoted start and recovered start stay distinct so update and recovery failures are told apart.
 {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-start-split-test-'));
  const fresh=path.join(dir,'fresh.app'),target=path.join(dir,'Attention.app'),backup=path.join(dir,'old.app');
  fs.mkdirSync(fresh);fs.mkdirSync(target);let promoted=0,recovered=0;
  try {
   await assert.rejects(replaceBundle(fresh,target,backup,{journal(){},copy(s,d){fs.cpSync(s,d,{recursive:true});},verify(){},
    move(s,d){fs.renameSync(s,d);},async startPromoted(){promoted++;throw Error('promoted failed');},async startRecovered(){recovered++;},async stop(){}}));
   assert.equal(promoted,1);assert.equal(recovered,1);assert(fs.existsSync(target));
  } finally {fs.rmSync(dir,{recursive:true,force:true});}
 }
 console.log('promoted start and recovered start stay separate across rollback recovery');
})().catch(e=>{console.error(e);process.exitCode=1;});
