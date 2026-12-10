// Run the window's actual section redraw (renderOnce) and 已完成 rendering as the periodic refresh does, no browser.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const piece=(from,to)=>source.slice(source.indexOf(from),source.indexOf(to));
const snippet=piece('  // Sections redraw when their data changes','  async function api(')+piece('  const DONE_GROUPS','  function doneRow(');
const document={activeElement:null,createElement:tag=>node(tag)};
function node(tag,text,cls){
  const el={tag,tagName:tag.toUpperCase(),textContent:text,className:cls,children:[],dataset:{},open:false,
    setAttribute(){},addEventListener(){},append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},
    focus(){document.activeElement=this},setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b},
    querySelectorAll(){const found=[];const walk=e=>e.children.forEach(c=>{if(c.dataset&&c.dataset.keep)found.push(c);walk(c);});walk(this);return found;}};
  if(tag==='textarea'){el.value='';el.selectionStart=0;el.selectionEnd=0;}
  return el;
}
const elements={'done-list':node('div'),'done-summary':node('p'),'answers':node('div')};
const signatures=new Map();
const api=new Function('$','node','t','localized','empty','doneRow','signatures','lang','document',
  snippet+';return {renderOnce,renderDone};')(id=>elements[id],node,(x,v)=>v?x.replace(/\{(\w+)\}/g,(m,k)=>v[k]):x,m=>m,
  (root,text)=>root.append(node('p',text)),item=>{const row=node('div',item.title);const menu=node('details');menu.dataset.keep='menu:'+item.id;row.append(menu);return row;},
  signatures,'zh',document);

// 已完成: 更早 and a row's ⋯ stay open through a refresh, whether or not the list changed.
const now=new Date('2026-12-08T12:00:00');
const items=[{id:'a',title:'today',completed_at:'2026-12-08T09:00:00'},{id:'b',title:'old',completed_at:'2026-11-01T09:00:00'}];
const earlier=()=>elements['done-list'].children.find(group=>group.tag==='details');
api.renderDone(items,now);
assert.equal(earlier().open,false,'更早 starts folded');
const first=earlier(); first.open=true; first.children[1].children[0].open=true;
api.renderDone(JSON.parse(JSON.stringify(items)),now);
assert.strictEqual(earlier(),first,'an unchanged list is not redrawn');
api.renderDone([...items,{id:'c',title:'new',completed_at:'2026-12-08T11:00:00'}],now);
assert.notStrictEqual(earlier(),first);
assert.equal(earlier().open,true,'a redraw keeps 更早 open');
assert.equal(earlier().children[1].children[0].open,true,"a redraw keeps the row's ⋯ menu open");

// The decision composer starts folded. Opening it and typing survive a dashboard refresh.
const renderDecisions=new Function('node','t','button','office','document','fresh',
  piece('  function renderDecisionForms','  const CLOSED')+';return renderDecisionForms;')(node,x=>x,title=>node('button',title),{},document,true);
const answer=n=>api.renderOnce('answers',n,root=>renderDecisions(root,[{decision_id:'d1',question:'Which option?'}]));
const composer=()=>elements.answers.children[0].children.find(child=>child.tag==='details');
answer(1);
assert.ok(composer(),'free-text decisions have an expandable reply');
assert.equal(composer().open,false);
composer().open=true;
const box=composer().children.find(child=>child.tag==='textarea');
box.value='选 B，因为'; box.focus(); box.setSelectionRange(3,3);
answer(2);
assert.equal(composer().open,true);
const again=composer().children.find(child=>child.tag==='textarea');
assert.notStrictEqual(again,box);
assert.equal(again.value,'选 B，因为'); assert.strictEqual(document.activeElement,again); assert.equal(again.selectionStart,3);
console.log('redraws keep what the user opened, typed and where the cursor was');

// Today shows one navigation control per task. Opening it does not dismiss the row.
let opened;
const renderWaiting=new Function('node','t','empty','button','openItem','inlineMarkdown',
  piece('  function renderWaitingItems','  function renderDecisionForms')+';return renderWaitingItems;')(
    node,x=>x,(root,text)=>root.append(node('p',text)),(title,click)=>Object.assign(node('button',title),{click}),
    id=>{opened=id},text=>({textContent:text}));
const home=node('div');
renderWaiting(home,[{item_id:'i1',title:'Task',description:'Pick a date'}]);
const [heading,description]=home.children[0].children;
assert.equal(home.children[0].children.length,2);
assert.equal(description.textContent,'Pick a date');
assert.equal(heading.children[0].textContent,'Task');
heading.children[0].click();
assert.equal(opened,'i1');
assert.equal(home.children.length,1);
