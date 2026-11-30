const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  let itemPage ='),source.indexOf('  $("load-more-items").addEventListener('));
const elements={'item-search':{value:''},'load-more-items':{},'item-page-count':{}};
let responses=[],calls=[],shown=[];
const controller=new Function('$','renderOnce','renderItems','t','json','announce',
  'let office={};'+snippet+';return {loadItems,syncItemPage,state:()=>itemPage};')
  (id=>elements[id],(id,value,fn)=>{shown=value.items;},()=>{},(text,values)=>text,
    async route=>{calls.push(route);const next=responses.shift();return typeof next==='function'?next():next;},()=>{});
const first=(snapshot='a',title='old')=>({snapshot,items:Array.from({length:200},(_,n)=>({id:'item-'+n,title})),total:205});
(async()=>{
  controller.syncItemPage(first());assert.equal(shown.length,200);
  responses.push({snapshot:'a',items:Array.from({length:5},(_,n)=>({id:'item-'+(200+n)})),total:205});
  await controller.loadItems(false);assert.equal(shown.length,205);assert(calls.at(-1).includes('snapshot=a'));
  controller.syncItemPage(first());assert.equal(shown.length,205);
  controller.syncItemPage(first('b','new'));assert.equal(shown.length,200);assert.equal(shown[0].title,'new');
  responses.push(()=>{throw Object.assign(Error('changed'),{status:409});},first('c','latest'));
  await controller.loadItems(false);assert.equal(shown[0].title,'latest');assert.equal(controller.state().snapshot,'c');
  let resolve;responses.push(()=>new Promise(r=>resolve=r));const pending=controller.loadItems(false);await Promise.resolve();
  const before=calls.length;await controller.loadItems(false);assert.equal(calls.length,before);
  elements['item-search'].value='new query';responses.push({snapshot:'c',items:[{id:'searched',title:'fresh'}],total:1});
  await controller.loadItems(true);resolve({snapshot:'c',items:[{id:'late-old'}],total:205});await pending;
  assert.deepEqual(shown.map(x=>x.id),['searched']);assert.equal(controller.state().loading,false);
  console.log('paging: preserve same snapshot, rebase edits, conflict recovery, one append, no stale response');
})().catch(error=>{console.error(error);process.exitCode=1;});
