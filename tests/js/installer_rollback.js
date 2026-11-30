const fs=require('fs'),path=require('path'),os=require('os'),assert=require('assert');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
 assert.equal(typeof installer.rollbackBundle,'function');
 assert.equal(typeof installer.writeBackupReceipt,'function');
 assert.equal(typeof installer.trustedBackups,'function');
 for(const fail of ['none','copy','verify','compatible','stop','promote','start']){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-rollback-test-'));
  const previous=path.join(dir,'previous.app'),target=path.join(dir,'Attention.app'),backup=path.join(dir,'before-rollback.app');
  fs.mkdirSync(previous);fs.writeFileSync(path.join(previous,'version'),'previous');fs.mkdirSync(target);fs.writeFileSync(path.join(target,'version'),'current');
  const phases=[];let failed=false,stops=0;
  function fault(name){if(fail===name&&!failed){failed=true;throw Error(name);}}
  const ops={journal:s=>phases.push(s.phase),copy(s,d){fault('copy');fs.cpSync(s,d,{recursive:true});},verify(){fault('verify');},compatible(){fault('compatible');},
   async beforeReplace(){fault('stop');stops++;},move(s,d){if(s.includes('staging'))fault('promote');fs.renameSync(s,d);},async start(){fault('start');},async stop(){}};
  try {
   if(fail==='none') {await installer.rollbackBundle(previous,target,backup,ops);assert.equal(fs.readFileSync(path.join(target,'version'),'utf8'),'previous');assert.equal(fs.readFileSync(path.join(backup,'version'),'utf8'),'current');}
   else {await assert.rejects(installer.rollbackBundle(previous,target,backup,ops));assert.equal(fs.readFileSync(path.join(target,'version'),'utf8'),'current');assert.equal(phases.at(-1),'recovered');}
   assert.equal(fs.readFileSync(path.join(previous,'version'),'utf8'),'previous');
   if(['copy','verify','compatible'].includes(fail))assert.equal(stops,0);
  }finally{fs.rmSync(dir,{recursive:true,force:true});}
 }
 const directory=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'attention-journal-test-'))),journal=path.join(directory,'journal.json');
 try {
  installer.ensureTransactionSettled(journal);
 for(const phase of ['preparing','moving_old','starting','recovering']) {
  fs.writeFileSync(journal,JSON.stringify({format:2,phase}),{mode:0o600});assert.throws(()=>installer.ensureTransactionSettled(journal));
  }
 fs.writeFileSync(journal,JSON.stringify({format:2,phase:'recovery_failed'}),{mode:0o600});
 assert.throws(()=>installer.ensureTransactionSettled(journal),/recovery failed/i);
 fs.writeFileSync(journal,JSON.stringify({format:1,phase:'starting'}),{mode:0o600});
 assert.throws(()=>installer.ensureTransactionSettled(journal),/malformed installer transaction/i);
 for(const phase of ['complete','recovered']) {fs.writeFileSync(journal,JSON.stringify({format:2,phase}));installer.ensureTransactionSettled(journal);}
  fs.chmodSync(journal,0o644);assert.throws(()=>installer.ensureTransactionSettled(journal));
 } finally {fs.rmSync(directory,{recursive:true,force:true});}
 {
  const dir=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'attention-trusted-backups-')));
  const first=path.join(dir,'Attention-0.1.0.app'),second=path.join(dir,'Attention-0.2.0.app'),third=path.join(dir,'Attention-0.3.0.app');
  fs.mkdirSync(first);fs.writeFileSync(path.join(first,'version'),'first');
  fs.mkdirSync(second);fs.writeFileSync(path.join(second,'version'),'second');
  fs.mkdirSync(third);fs.writeFileSync(path.join(third,'version'),'third');
  installer.writeBackupReceipt(first,{created_at:'2024-01-02T00:00:00.000Z',reason:'replace'});
  installer.writeBackupReceipt(second,{created_at:'2024-01-03T00:00:00.000Z',reason:'rollback'});
  fs.writeFileSync(path.join(second,'version'),'tampered');
  assert.deepEqual(installer.trustedBackups(dir),[first]);
  installer.writeBackupReceipt(third,{created_at:'2024-01-04T00:00:00.000Z',reason:'replace'});
  assert.deepEqual(installer.trustedBackups(dir),[first,third]);
  assert.equal(installer.readBackupReceipt(second),null);
  fs.writeFileSync(third+'.receipt.json',JSON.stringify({schema:1,bundle:'wrong.app',created_at:'2024-01-04T00:00:00.000Z',reason:'replace',fingerprint:'0'.repeat(64)}),{mode:0o600});
  assert.deepEqual(installer.trustedBackups(dir),[first]);
  fs.rmSync(dir,{recursive:true,force:true});
 }
 console.log('rollback: copied prior preserved, staged validation, known failure restores current; unfinished journal blocks destructive commands');
})().catch(error=>{console.error(error);process.exitCode=1;});
