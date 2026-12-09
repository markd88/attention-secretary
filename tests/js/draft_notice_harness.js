// The window says when an unsent message to the secretary is holding back the user's latest changes.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  function renderDraftNotice(tabs) {');
const snippet=source.slice(start,source.indexOf('  async function refreshTerminals() {',start)).replace(/selectedPage/g,'env.page').replace(/office\?/g,'env.office?');
function node(tag,text,cls){return {tag,textContent:text||'',className:cls,children:[],dataset:{},id:'',
  setAttribute(){},append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},addEventListener(n,f){this['on'+n]=f}};}
const root=Object.assign(node('div'),{hidden:true}),env={page:'today',office:{pending_inputs:2}};let went=null;
const render=new Function('$','node','t','lang','env','showPage','openTerminal',snippet+';return renderDraftNotice;')(
  ()=>root,node,x=>x,'zh',env,p=>{went=p;},()=>{});
const tabs=draft=>[{key:'secretary',user_draft_pending:draft},{key:'exec-1',user_draft_pending:true}];
render(tabs(true)); assert.equal(root.hidden,false,'unsent words holding back changes: say so');
const text=JSON.stringify(root.children.map(c=>[c.textContent,...(c.children||[]).map(x=>x.textContent)]));
assert(text.includes('秘书那里有一条你没发出的消息') && text.includes('秘书优先听你说话') && text.includes('去发出 →'));
root.children.find(c=>c.textContent==='去发出 →').onclick(); assert.equal(went,'terminal');
render(tabs(false)); assert.equal(root.hidden,true,'nothing unsent');
env.office.pending_inputs=0; render(tabs(true)); assert.equal(root.hidden,true,'unsent words but nothing waiting');
env.office.pending_inputs=1; env.page='terminal'; render(tabs(true)); assert.equal(root.hidden,true,'on the secretary page it is in front of them');
console.log('draft notice: only when unsent words hold back changes, away from the secretary');
