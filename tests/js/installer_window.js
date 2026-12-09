const path=require('path'),assert=require('assert');
const installer=require(path.join(__dirname,'../../packaging/npm/bin/attention.js'));
(async()=>{
  let pattern;
  let flags;
  const pids=installer.windowProcesses('/Applications/Attention.app',(cmd,args)=>{flags=args.slice(0,-1);pattern=args.at(-1);return {ok:true,out:'12\n34\n'};});
  // -a: started from the app's own update button, the window app is the updater's ancestor; pgrep skips ancestors
  // unless asked (the 0.1.5 update left the old window open this way).
  assert(flags.includes('-a') && flags.includes('-f'));
  assert.deepEqual(pids,[12,34]);
  assert(new RegExp(pattern).test('/Applications/Attention.app/Contents/MacOS/Attention'));
  assert(!new RegExp(pattern).test('/Applications/AttentionXapp/Contents/MacOS/Attention'));   // the dot is literal
  assert(!new RegExp(pattern).test('/tmp/x/Applications/Attention.app/Contents/MacOS/Attention'));
  assert.deepEqual(installer.windowProcesses('/Applications/Attention.app',()=>({ok:false,out:''})),[]);  // none running
  console.log('installer window: finds only the replaced copy\'s window app');
})().catch(error=>{console.error(error);process.exitCode=1;});
