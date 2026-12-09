// Run the window's actual "标记完成" action without a browser: the details must close, not reopen on the done item.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  async function completeItem(');
assert(start>=0,'completeItem is missing');
const snippet=source.slice(start,source.indexOf('\n  }\n',start)+4);
const calls=[],opened=[],notices=[];
const dialog={open:true,close(){this.open=false;calls.push('close');}};
const completeItem=new Function('json','openItem','afterItemsChanged','announce','t','$','window','setTimeout','flashNotice',
  snippet+';return completeItem;')(
  async(route,body)=>{calls.push(['post',route,body]);return {};},
  async id=>{opened.push(id);dialog.open=true;},
  async()=>{calls.push('refresh');},
  text=>notices.push(text),x=>x,
  id=>id==='detail-dialog'?dialog:{textContent:notices.at(-1)},
  {webkit:{messageHandlers:{itemCompleted:{postMessage:id=>calls.push(['native',id])}}}},
  ()=>{},text=>notices.push(text));
(async()=>{
  await completeItem({id:'one',revision:4});
  assert.deepEqual(calls[0],['post','/v1/items/one',{fields:{stage:'completed'},expected_revision:4}]);
  assert.equal(dialog.open,false,'the details close once the item is done');
  assert.deepEqual(opened,[],'the done item is not reopened');
  assert(calls.includes('refresh'),'the lists refresh');
  assert.equal(notices.at(-1),'已完成，移到「已完成」里了。');
  console.log('mark done: details close, lists refresh, the user is told where it went');
})().catch(error=>{console.error(error);process.exit(1);});
