// The notice about an unsent message to the secretary: up while it holds back the user's changes, on every page (with
// 回到草稿 → away from the secretary), then "handing over" once the words are gone, until the changes are delivered.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  var draftNoticeActive = false');
const snippet=source.slice(start,source.indexOf('  async function refreshTerminals() {',start)).replace(/selectedPage/g,'env.page').replace(/office\?/g,'env.office?');
function node(tag,text,cls){return {tag,textContent:text||'',className:cls,children:[],dataset:{},id:'',
  setAttribute(){},append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},addEventListener(n,f){this['on'+n]=f}};}
const root=Object.assign(node('div'),{hidden:true}),env={page:'today',office:{pending_inputs:2}};let went=null;
const render=new Function('$','node','t','lang','env','showPage','openTerminal',snippet+';return renderDraftNotice;')(
  ()=>root,node,x=>x,'zh',env,p=>{went=p;},()=>{});
const tabs=draft=>[{key:'secretary',user_draft_pending:draft,user_typing:draft},{key:'exec-1',user_draft_pending:true,user_typing:true}];
const words=()=>JSON.stringify(root.children.map(c=>[c.textContent,...(c.children||[]).map(x=>x.textContent)]));
env.office.pending_inputs=0; render(tabs(true)); assert.equal(root.hidden,true,'unsent words, nothing held back: quiet');
env.office.pending_inputs=2; render(tabs(true)); assert.equal(root.hidden,false);
assert(words().includes('秘书在等你发出那条消息') && words().includes('秘书优先听你说话') && words().includes('回到草稿 →'));
root.children.find(c=>c.textContent==='回到草稿 →').onclick(); assert.equal(went,'terminal');
env.page='terminal'; render(); assert.equal(root.hidden,false,'stays on the secretary page');
assert(words().includes('秘书在等你发出那条消息') && !words().includes('回到草稿 →'),'no link where the words already are');
render(tabs(false)); assert.equal(root.hidden,false,'deleted or sent: still on until the changes are delivered');
assert(words().includes('正在把你刚才的改动交给秘书'));
env.office.pending_inputs=0; render(tabs(false)); assert.equal(root.hidden,true,'delivered: gone');
env.office.pending_inputs=1; render(tabs(false)); assert.equal(root.hidden,true,'an ordinary delivery never shows it');
// Just pressed Enter (the Host waits a moment for the turn to start) or a message already sent: nothing typed, no notice.
env.office.pending_inputs=1; render([{key:'secretary',user_draft_pending:true,user_typing:false}]);
assert.equal(root.hidden,true,'an empty input box is never "waiting for you to send"');
console.log('draft notice: stays until the held-back changes reach the secretary');
