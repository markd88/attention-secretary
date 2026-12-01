const path=require('path'),assert=require('assert');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
  let pattern;
  const pids=installer.windowProcesses('/Applications/Attention.app',(cmd,args)=>{pattern=args[1];return {ok:true,out:'12\n34\n'};});
  assert.deepEqual(pids,[12,34]);
  assert(new RegExp(pattern).test('/Applications/Attention.app/Contents/MacOS/Attention'));
  assert(!new RegExp(pattern).test('/Applications/AttentionXapp/Contents/MacOS/Attention'));   // the dot is literal
  assert(!new RegExp(pattern).test('/tmp/x/Applications/Attention.app/Contents/MacOS/Attention'));
  assert.deepEqual(installer.windowProcesses('/Applications/Attention.app',()=>({ok:false,out:''})),[]);  // none running
  console.log('installer window: finds only the replaced copy\'s window app');
})().catch(error=>{console.error(error);process.exitCode=1;});
