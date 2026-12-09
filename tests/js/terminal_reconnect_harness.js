// Run the window's actual terminal stream loop against a fake Host: the secretary exits and reopens on the same session.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  async function secretaryReopened('),source.indexOf('  window.addEventListener("resize"'));
const sse=frames=>{const bytes=new TextEncoder().encode(frames.map(f=>'data: '+JSON.stringify(f)+'\n\n').join(''));let sent=false;
  return {ok:true,body:{getReader:()=>({read:async()=>{if(sent)return {done:true};sent=true;return {value:bytes,done:false};}})}};};
const b64=text=>Buffer.from(text).toString('base64');
function run(key,streams,listings){
  const term={key,abort:null},urls=[],writes=[],state={resets:0,listingCalls:0};
  const xterm={write:data=>writes.push(typeof data==='string'?data:Buffer.from(data).toString()),reset:()=>{state.resets++;writes.length=0;}};
  const fetch=async url=>{urls.push(url);const next=streams.shift();if(!next){term.key=null;throw Error('done');}return next;};
  const json=async route=>{assert.equal(route,'/v1/terminals');state.listingCalls++;const next=listings.shift();if(!next)term.key=null;return next||{terminals:[]};};
  const stream=new Function('term','capability','fetch','json','t','setTerminalLoading','terminalOutputArrived','refreshAfterReply','setTimeout',
    snippet+';return streamTerminal;')(term,'token',fetch,json,text=>text,()=>{},()=>{},()=>{},fn=>setImmediate(fn));
  return stream(key,xterm).then(()=>({urls,writes,state}));
}
(async()=>{
  // The secretary restarts (a Skill was added, the language changed): the window waits and joins the reopened session.
  const reopened=await run('secretary',
    [sse([{offset:5,start:0,open:true,data:b64('hello')},{offset:5,open:false,data:''}]),
     sse([{offset:5,start:0,open:true,data:b64('again')}])],
    [{terminals:[{key:'secretary',open:false}]},{terminals:[{key:'secretary',open:true}]}]);
  assert.equal(reopened.state.resets,1,'the old session screen is cleared once the new one is up');
  assert(reopened.urls[1].includes('after=0'),'the reopened terminal is read from its start: '+reopened.urls[1]);
  assert(reopened.writes.join('').includes('again'),'output of the reopened session reaches the window');
  assert(!reopened.writes.join('').includes('会话已结束'),'no dead-end "session ended" line');
  // While it is still closed the window says the secretary is reopening, not that it is over.
  const waiting=await run('secretary',[sse([{offset:5,start:0,open:true,data:b64('hello')},{offset:5,open:false,data:''}])],
    [{terminals:[{key:'secretary',open:false}]}]);
  assert(waiting.writes.join('').includes('秘书正在重新打开'),waiting.writes.join(''));
  assert.equal(waiting.state.resets,0);
  // An executor tab that ends stays ended: it is reopened from its task, not automatically.
  const executor=await run('item-1',[sse([{offset:2,start:0,open:true,data:b64('ok')},{offset:2,open:false,data:''}])],[]);
  assert.equal(executor.state.listingCalls,0);
  assert(executor.writes.join('').includes('会话已结束'));
  console.log('terminal reconnect: the secretary window rejoins the reopened session; executor tabs stay ended');
})().catch(error=>{console.error(error);process.exitCode=1;});
