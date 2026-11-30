const fs=require('fs'),path=require('path'),os=require('os'),assert=require('assert');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
 assert.equal(typeof installer.recoverBundle,'function');
 for(const phase of ['preparing','copied','validated','stopping_old','moving_old','promoting','starting','recovering','restoring_old','restarting_old']){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-recover-test-'));
  const target=path.join(dir,'Attention.app'),backup=path.join(dir,'old.app'),staging=target+'.staging-100',fresh=path.join(dir,'fresh.app');
  function make(folder,version){fs.mkdirSync(folder);fs.writeFileSync(path.join(folder,'version'),version);}
  const moved=['promoting','starting','recovering','restoring_old'].includes(phase),promoted=['starting','recovering'].includes(phase);
  if(moved)make(backup,'old');else make(target,'old');
  if(promoted)make(target,'new');else if(phase!=='preparing')make(staging,'new');
  const state={format:2,target,backup,staging,fresh,phase,had_old:true,old_hash:'old',new_hash:'new'},journal=[];let starts=0,stops=0;
  const ops={fingerprint:p=>fs.readFileSync(path.join(p,'version'),'utf8'),verify(){},compatible(){},journal:s=>journal.push(s.phase),move(s,d){fs.renameSync(s,d);},async start(){starts++;},async stop(){stops++;}};
  try {
   await installer.recoverBundle(state,ops);
   assert.equal(fs.readFileSync(path.join(target,'version'),'utf8'),'old');assert.equal(journal.at(-1),'recovered');
   if(['preparing','copied','validated'].includes(phase)){assert.equal(starts,0);assert.equal(stops,0);}
   else assert.equal(starts,1);
   if(promoted)assert(fs.existsSync(backup+'.failed-new'));
  }finally{fs.rmSync(dir,{recursive:true,force:true});}
 }
 // A foreign target or incompatible previous schema must never be moved/stopped.
 for(const mode of ['foreign','incompatible']){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'attention-recover-refuse-'));
  const target=path.join(dir,'Attention.app'),backup=path.join(dir,'old.app');fs.mkdirSync(target);fs.mkdirSync(backup);
  fs.writeFileSync(path.join(target,'version'),mode==='foreign'?'foreign':'new');fs.writeFileSync(path.join(backup,'version'),'old');
  let writes=0;
  try {await assert.rejects(installer.recoverBundle({format:2,phase:'starting',target,backup,had_old:true,old_hash:'old',new_hash:'new'},
   {fingerprint:p=>fs.readFileSync(path.join(p,'version'),'utf8'),verify(){},compatible(){if(mode==='incompatible')throw Error('schema');},journal(){writes++;},move(){writes++;},async stop(){writes++;},async start(){writes++;}}));assert.equal(writes,0);}
  finally{fs.rmSync(dir,{recursive:true,force:true});}
 }
 console.log('recover: every phase identity-checked, old state restored, foreign/schema refusal before writes');
})().catch(error=>{console.error(error);process.exitCode=1;});
