const fs=require('fs'),path=require('path'),os=require('os'),assert=require('assert'),{spawn}=require('child_process');
const installerPath=path.join(__dirname,'../../packaging/npm/bin/attention.js');
const installer=require(installerPath);
(async()=>{
 assert.equal(typeof installer.withInstallLock,'function');
 const root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'attention-lock-test-')));
 try {
  await installer.withInstallLock(async()=>{
   await assert.rejects(installer.withInstallLock(async()=>assert.fail('entered concurrent lock'),root));
  },root);
  await assert.rejects(installer.withInstallLock(async()=>{throw Error('action failure');},root),/action failure/);
  await installer.withInstallLock(async()=>{},root);
  const child=spawn(process.execPath,['-e',`const i=require(process.argv[1]);i.withInstallLock(async()=>{process.stdout.write('LOCKED\\n');await new Promise(r=>setTimeout(r,30000));},process.argv[2]).catch(e=>{process.stderr.write(e.message);process.exitCode=1;});`,installerPath,root],{stdio:['ignore','pipe','pipe']});
  await new Promise((resolve,reject)=>{child.stdout.once('data',resolve);child.once('exit',()=>reject(Error('child exited without lock')));});
  await assert.rejects(installer.withInstallLock(async()=>assert.fail('entered live owner lock'),root));
  const ended=new Promise(resolve=>child.once('exit',resolve));child.kill('SIGKILL');await ended;
  await installer.withInstallLock(async()=>{},root);
  assert(fs.existsSync(path.join(root,'installer-v2.lock')));
  const linkRoot=path.join(root,'link');fs.symlinkSync(root,linkRoot);
  await assert.rejects(installer.withInstallLock(async()=>assert.fail('symlink root'),linkRoot));
  console.log('install lock: live exclusion, exception/kill release, retained inode and symlink refusal');
 }finally{fs.rmSync(root,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
