const fs=require('fs'),os=require('os'),path=require('path'),assert=require('assert'),{spawnSync}=require('child_process');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
const root=fs.mkdtempSync(path.join(os.tmpdir(),'attn-copies-'));
try {
  const system=path.join(root,'Applications'),user=path.join(root,'home','Applications'),plist=path.join(root,'service.plist');
  const app=dir=>{const a=path.join(dir,'Attention.app');fs.mkdirSync(path.join(a,'Contents/Resources/backend'),{recursive:true});return a;};
  const service=program=>{fs.writeFileSync(plist,JSON.stringify({Label:'ai.attention.host',ProgramArguments:[program,'serve']}));
    assert.ok(spawnSync('/usr/bin/plutil',['-convert','xml1',plist]).status===0);};
  const dirs=[system,user];
  assert.equal(installer.installedApp(dirs,plist),null);
  const mine=app(user);
  assert.equal(installer.installedApp(dirs,plist),mine);                          // one copy, no service yet
  const dragged=app(system);
  service(path.join(mine,'Contents/Resources/backend/attention-backend'));
  assert.equal(installer.installedApp(dirs,plist),mine);                          // the copy the service runs wins
  assert.deepEqual(installer.installedCopies(dirs).filter(a=>a!==mine),[dragged]);
  service(path.join(root,'elsewhere/Attention.app/Contents/Resources/backend/attention-backend'));
  assert.equal(installer.installedApp(dirs,plist),dragged);                       // unknown owner: first folder, as before
  fs.writeFileSync(plist,'not a plist');
  assert.equal(installer.installedApp(dirs,plist),dragged);
  console.log('installer copies: updates the copy the service runs; falls back to the first folder');
} finally { fs.rmSync(root,{recursive:true,force:true}); }
