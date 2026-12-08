// Run the window's actual section redraw (renderOnce) and 已完成 rendering as the periodic refresh does, no browser.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const piece=(from,to)=>source.slice(source.indexOf(from),source.indexOf(to));
const snippet=piece('  // Sections redraw when their data changes','  async function api(')+piece('  const DONE_GROUPS','  function doneRow(');
const document={activeElement:null};
function node(tag,text,cls){
  const el={tag,tagName:tag.toUpperCase(),textContent:text,className:cls,children:[],dataset:{},open:false,
    append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},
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

// Any section: typed text and the cursor survive a redraw.
const answer=data=>api.renderOnce('answers',data,root=>{const box=node('textarea');box.dataset.keep='answer:d1';root.append(box);});
answer({n:1});
const box=elements.answers.children[0]; box.value='选 B，因为'; box.focus(); box.setSelectionRange(3,3);
answer({n:2});
const again=elements.answers.children[0];
assert.notStrictEqual(again,box);
assert.equal(again.value,'选 B，因为'); assert.strictEqual(document.activeElement,again); assert.equal(again.selectionStart,3);
console.log('redraws keep what the user opened, typed and where the cursor was');
