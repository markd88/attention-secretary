// Run the window's actual handling of the secretary's delete requests: the confirmation opens where the user is,
// once per request, one at a time, and the answer goes back as the decision. In the secretary's chat it is a bar
// docked under the terminal; on other pages the usual dialog.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  const deletePrompted = new Set();');
const snippet=source.slice(start,source.indexOf('  async function deleteItem(',start)).replace(/selectedPage/g,'env.page');
function node(tag,text,cls){const el={tag,textContent:text||'',className:cls,children:[],listeners:{},
  append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},addEventListener(n,f){this.listeners[n]=f}};return el;}
const stage={classList:{set:new Set(),add(c){this.set.add(c)},remove(c){this.set.delete(c)}}};
const bar=Object.assign(node('div'),{hidden:true,parentElement:stage}),dialog={open:false};
const env={page:'today'},term={key:'secretary',fit:null},asked=[],sent=[],flashed=[];let answer=true;
const confirmDelete=(title,options)=>{asked.push([title,options]);dialog.open=true;return Promise.resolve(answer).finally(()=>{dialog.open=false;});};
const prompt=new Function('$','node','t','document','env','term','confirmDelete','json','afterItemsChanged','requestAnimationFrame','flashNotice',
  snippet+';return promptRequestedDeletes;')(id=>id==='confirm-dialog'?dialog:bar,node,(x,v)=>v?x.replace(/\{(\w+)\}/g,(m,k)=>v[k]):x,
  {createTextNode:text=>({textContent:text})},env,term,confirmDelete,async(route,body)=>{sent.push([route,body]);return {};},async()=>{},f=>f(),
  text=>flashed.push(text));
const request=(id,title)=>({decision_id:id,payload_hash:'h-'+id,proposal:{kind:'delete_item',item_id:'i-'+id,title}});
const press=label=>bar.children.find(c=>c.textContent===label).listeners.click();
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
  // On the Today page: the usual dialog, marked as the secretary asking, once per request.
  await prompt([{decision_id:'q',proposal:{kind:'choice'}},request('d1','机票')]);
  assert.deepEqual(asked,[['机票',{asked:true}]]);
  assert.deepEqual(sent,[['/v1/decisions/d1/resolve',{answer:{approved:true},payload_hash:'h-d1'}]]);
  assert.deepEqual(flashed,['已删除「机票」。'],'says it was deleted');
  await prompt([request('d1','机票')]); assert.equal(asked.length,1,'each request is asked once');
  dialog.open=true; await prompt([request('d2','旧事项')]); dialog.open=false;
  assert.equal(asked.length,1,'never on top of another confirmation');
  answer=false; await prompt([request('d2','旧事项')]);
  assert.deepEqual(sent.at(-1),['/v1/decisions/d2/resolve',{answer:{approved:false},payload_hash:'h-d2'}],'保留 says no');
  assert.equal(flashed.length,1,'nothing to report when kept');
  // In the secretary's chat: a bar under the terminal, no dialog.
  env.page='terminal';
  let done=prompt([request('d3','健身包')]); await tick();
  assert.equal(bar.hidden,false); assert(stage.classList.set.has('confirming')); assert.equal(asked.length,2,'no dialog in the chat');
  await prompt([request('d3','健身包'),request('d4','别的')]); assert.equal(sent.length,2,'one at a time');
  press('彻底删除'); await done;
  assert.deepEqual(sent.at(-1),['/v1/decisions/d3/resolve',{answer:{approved:true},payload_hash:'h-d3'}]);
  // In the chat, the bar itself says it's done, then folds away.
  assert.equal(bar.hidden,false); assert.equal(bar.children[0].textContent,'✓ 已删除「健身包」。'); assert.equal(flashed.length,1);
  // Answered on the card instead: the bar goes away and nothing more is sent.
  done=prompt([request('d4','别的')]); await tick(); assert.equal(bar.hidden,false);
  await prompt([]); await done;
  assert.equal(bar.hidden,true); assert.equal(sent.length,3);
  done=prompt([request('d5','最后一件')]); await tick(); press('彻底删除'); await done;
  assert.equal(bar.children[0].textContent,'✓ 已删除「最后一件」。');
  await new Promise(r=>setTimeout(r,3100));
  assert.equal(bar.hidden,true,'the done line folds away'); assert(!stage.classList.set.has('confirming'));
  console.log("secretary's delete requests: confirmed where the user is, once each");
})().catch(error=>{console.error(error);process.exit(1);});
