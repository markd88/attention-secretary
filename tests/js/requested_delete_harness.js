// Run the window's actual handling of the secretary's delete requests: the confirmation opens where the user is,
// once per request, one at a time, and the answer goes back as the decision.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  const deletePrompted = new Set();');
const snippet=source.slice(start,source.indexOf('  async function deleteItem(',start));
const dialog={open:false},asked=[],sent=[];let answer=true,refreshed=0;
const confirmDelete=(title,options)=>{asked.push([title,options]);dialog.open=true;return Promise.resolve(answer).finally(()=>{dialog.open=false;});};
const prompt=new Function('$','confirmDelete','json','afterItemsChanged',snippet+';return promptRequestedDeletes;')(
  ()=>dialog,confirmDelete,async(route,body)=>{sent.push([route,body]);return {};},async()=>{refreshed++;});
const request=(id,title)=>({decision_id:id,payload_hash:'h-'+id,proposal:{kind:'delete_item',item_id:'i-'+id,title}});
(async()=>{
  const other={decision_id:'q',proposal:{kind:'choice'}};
  await prompt([other,request('d1','机票')]);
  assert.deepEqual(asked,[['机票',{asked:true}]],'opens the same dialog, marked as the secretary asking');
  assert.deepEqual(sent,[['/v1/decisions/d1/resolve',{answer:{approved:true},payload_hash:'h-d1'}]]);
  assert.equal(refreshed,1);
  await prompt([request('d1','机票')]);                     // the next refresh still lists it for a moment
  assert.equal(asked.length,1,'each request is asked once');
  dialog.open=true; await prompt([request('d2','旧事项')]); dialog.open=false;
  assert.equal(asked.length,1,'never on top of another confirmation');
  answer=false; await prompt([request('d2','旧事项')]);
  assert.deepEqual(sent.at(-1),['/v1/decisions/d2/resolve',{answer:{approved:false},payload_hash:'h-d2'}],'保留 says no');
  console.log("secretary's delete requests: confirmed where the user is, once each");
})().catch(error=>{console.error(error);process.exit(1);});
