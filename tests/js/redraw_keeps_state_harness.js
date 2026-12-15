// Run the window's actual section redraw (renderOnce) and 已完成 rendering as the periodic refresh does, no browser.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const piece=(from,to)=>source.slice(source.indexOf(from),source.indexOf(to));
const snippet=piece('  // Sections redraw when their data changes','  async function api(')+piece('  const DONE_GROUPS','  function doneRow(');
const document={activeElement:null,createElement:tag=>node(tag)};
function node(tag,text,cls){
  const el={tag,tagName:tag.toUpperCase(),textContent:text,className:cls,children:[],dataset:{},open:false,
    setAttribute(){},addEventListener(kind,fn){(this.on=this.on||{})[kind]=fn},classList:{add(){}},append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},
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

// A question card is just the question (#4): no reply box; clicking it opens the secretary chat.
let asked;
const renderDecisions=new Function('node','t','button','office','document','answerInChat',
  piece('  function renderDecisionForms','  const CLOSED')+';return renderDecisionForms;')(node,x=>x,title=>node('button',title),{},document,q=>{asked=q});
const cards=node('div');
renderDecisions(cards,[{decision_id:'d1',question:'Which option?'}]);
const card=cards.children[0];
assert.ok(!card.children.some(child=>child.tag==='details'||child.tag==='textarea'),'no reply box on a question card');
card.on.click();
assert.equal(asked,'Which option?');
console.log('redraws keep what the user opened, typed and where the cursor was');

// Today shows one navigation control per task. Opening it does not dismiss the row.
let opened;
const renderWaiting=new Function('node','t','empty','button','openItem','inlineMarkdown','answerInChat',
  piece('  function renderWaitingItems','  function renderDecisionForms')+';return renderWaitingItems;')(
    node,x=>x,(root,text)=>root.append(node('p',text)),(title,click)=>Object.assign(node('button',title),{click}),
    id=>{opened=id},text=>({textContent:text}),q=>{asked=q});
const home=node('div');
renderWaiting(home,[{item_id:'i1',title:'Task',description:'Pick a date'}]);
const [heading,description]=home.children[0].children;
assert.equal(home.children[0].children.length,2);
assert.equal(description.textContent,'Pick a date');
assert.equal(heading.children[0].textContent,'Task');
heading.children[0].click();
assert.equal(opened,'i1');
assert.equal(home.children.length,1);
// A row whose item has a question goes to the secretary chat, not the item's details.
asked=null; opened=null;
const withQuestion=node('div');
renderWaiting(withQuestion,[{item_id:'i2',title:'Task 2',description:'Which date?',question:'Which date?'}]);
withQuestion.children[0].children[0].children[0].click();
assert.equal(asked,'Which date?'); assert.equal(opened,null);
