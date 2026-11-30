const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const helpers=source.slice(source.indexOf('  function openableExecution('),source.indexOf('  // Turn a ledger deadline'));
const itemRowSnippet=source.slice(source.indexOf('  function itemRow('),source.indexOf('  function renderItems('));
const node=(tag,text,cls)=>({tag,text:text??'',className:cls||'',children:[],childNodes:[],type:null,click:null,
  classList:{add(){}},append(...values){this.children.push(...values);this.childNodes=this.children;},
  addEventListener(name,handler){if(name==='click')this.click=handler;}});
const opened=[],items=[];
const button=(text,click)=>({tag:'button',text,type:'button',classList:{add(){}},click});
const build=new Function('node','button','t','openExecutionTerminal','openItem','deadlineOf','daysUntil','displayLabel','DISPLAY','CLOSED',
  helpers+itemRowSnippet+';return {openableExecution,itemRow};');
const {openableExecution,itemRow}=build(node,button,x=>x,id=>opened.push(id),id=>items.push(id),()=>null,()=>0,x=>x,{},[]);
assert.equal(openableExecution(null),null);
assert.equal(openableExecution({state:'none',entries:[]}),null);
assert.equal(openableExecution({state:'single',entries:[{execution_id:'a',can_open:false}]}),null);
assert.equal(openableExecution({state:'single',entries:[{execution_id:'b',can_open:true}]}).execution_id,'b');
const quick=itemRow({id:'item-1',title:'Write tests',stage:'planned',execution_entry:{state:'single',entries:[{execution_id:'exec-1',can_open:true}]}});
assert.equal(quick.children.length,2);
quick.children[0].click();
quick.children[1].click();
assert.deepEqual(items,['item-1']);
assert.deepEqual(opened,['exec-1']);
const plain=itemRow({id:'item-2',title:'No session',stage:'planned',execution_entry:{state:'none',entries:[]}});
assert.equal(plain.children.length,1);
const researching=itemRow({id:'item-3',title:'Look into CPT',stage:'exploring',execution_entry:{state:'single',entries:[],initiative:{state:'running'}}});
assert.equal(researching.children[0].children[0].children[1].text,'秘书调研中');
const waiting=itemRow({id:'item-4',title:'Queued',stage:'planned',execution_entry:{state:'single',entries:[],initiative:{state:'queued',position:2}}});
assert.equal(waiting.children[0].children[0].children[1].text,'秘书排队调研');
console.log('task quick entry: explicit open-execution shortcut only for single openable session; detail click unchanged');
