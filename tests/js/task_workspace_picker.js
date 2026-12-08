const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  let taskWorkspacePicker='),source.indexOf('  async function openItem('));
const messages=[],calls=[],window={webkit:{messageHandlers:{selectTaskWorkspace:{postMessage(value){messages.push(value)}}}}};
function node(tag,text,cls){return {tag,textContent:text,className:cls,children:[],events:{},append(...v){this.children.push(...v)},addEventListener(n,f){this.events[n]=f}};}
const button=(text,click)=>({...node('button',text),click});
const json=async(route,body)=>{calls.push({route,body});return {};};
const copies=[];
const render=new Function('window','node','button','t','crypto','json','openItem','refresh','announce','copyText',snippet+';return renderTaskWorkspace;')(
  window,node,button,x=>x,{randomUUID:()=>String(messages.length)+'-token'},json,async()=>{},async()=>{},()=>{},x=>copies.push(x));
const tick=()=>new Promise(r=>setTimeout(r,0));
(async()=>{
  // No folder yet: one "选择文件夹" button opens Finder; the chosen folder is saved at once.
  const root=node('div');render(root,{id:'one',revision:1});
  const row=root.children[0],choose=row.children.at(-1).children[0];
  assert.equal(choose.textContent,'选择文件夹');
  choose.click();assert.deepEqual(messages[0],{mode:'existing',token:'0-token'});
  window.ddSetTaskWorkspacePath('wrong','/wrong');await tick();assert.equal(calls.length,0);
  window.ddSetTaskWorkspacePath('0-token','/chosen');await tick();
  assert.deepEqual(calls[0],{route:'/v1/items/one/workspace',body:{choice:'existing',path:'/chosen',expected_revision:1}});
  window.ddSetTaskWorkspacePath('0-token','/again');await tick();assert.equal(calls.length,1);   // one answer per pick
  // A picker opened for an earlier view of the task is ignored once the details re-render.
  choose.click();const stale=messages[1].token;render(node('div'),{id:'one',revision:2,project_dir:'/chosen'});
  window.ddSetTaskWorkspacePath(stale,'/late');await tick();assert.equal(calls.length,1);
  // With a folder: change and remove; remove saves "none".
  const set=node('div');render(set,{id:'one',revision:2,project_dir:'/chosen'});
  const [change,remove]=set.children[0].children.at(-1).children;
  const shown=set.children[0].children[1];shown.events.click();assert.deepEqual(copies,['/chosen']);   // click copies the full path
  assert.equal(change.textContent,'更改');remove.click();await tick();
  assert.deepEqual(calls[1].body,{choice:'none',path:null,expected_revision:2});
  // A done task's folder is only shown (and still copies): no choosing, changing or removing.
  const done=node('div');render(done,{id:'two',revision:3,project_dir:'/kept',stage:'completed'},undefined,false);
  assert.equal(done.children[0].children.at(-1).children.length,0);
  done.children[0].children[1].events.click();assert.deepEqual(copies,['/chosen','/kept']);
  console.log('project folder row: picker token bound, saves at once, stale picker ignored, remove clears, done is read-only');
})().catch(error=>{console.error(error);process.exit(1);});
