const path=require('path'),assert=require('assert');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
const current=require(path.join(__dirname,'../../packaging/npm/package.json')).version;
(async()=>{
  const lines=[];const write=process.stdout.write.bind(process.stdout);
  process.stdout.write=text=>{lines.push(String(text));return true;};
  try {
    await installer.cliUpdateHint(async()=>({version:'999.0.0'}));
    await installer.cliUpdateHint(async()=>({version:current}));
    await installer.cliUpdateHint(async()=>{throw Error('offline');});
  } finally {process.stdout.write=write;}
  assert.equal(lines.length,1);
  assert(lines[0].includes('999.0.0') && lines[0].includes('npm install -g attention-secretary@latest'));
  console.log('cli hint: only when npm has a newer command; offline is quiet');
})().catch(error=>{console.error(error);process.exitCode=1;});
