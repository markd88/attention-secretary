// The window's notices: what a click did goes away by itself (success 4 s, error 8 s) and can be closed; a state
// notice stays until the state changes.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  let noticeTimer = null;');
const snippet=source.slice(start,source.indexOf('  const when = value =>',start));
function node(tag,text,cls){return {tag,textContent:text||'',className:cls,children:[],setAttribute(){},addEventListener(n,f){this['on'+n]=f}};}
const root={hidden:true,dataset:{},className:'',children:[],replaceChildren(...v){this.children=v}};
const timers=[];const fake={setTimeout:(f,ms)=>{timers.push({f,ms});return timers.length;},clearTimeout:()=>{}};
const announce=new Function('$','node','t','setTimeout','clearTimeout',snippet+';return announce;')(()=>root,node,x=>x,fake.setTimeout,fake.clearTimeout);
announce('出错了');
assert.equal(root.className,'notice-error'); assert(root.children.some(c=>c.className==='notice-close'),'closable');
assert.equal(timers.at(-1).ms,8000); timers.at(-1).f(); assert.equal(root.hidden,true,'an error goes away by itself');
announce('已删除','success'); assert.equal(timers.at(-1).ms,4000);
root.children.find(c=>c.className==='notice-close').onclick(); assert.equal(root.hidden,true,'× closes it at once');
const before=timers.length; announce('工作已暂停','state');
assert.equal(root.className,'notice-state'); assert.equal(timers.length,before,'a state stays'); assert(!root.children.some(c=>c.className==='notice-close'));
console.log('notices: clicks fade (4 s / 8 s) and close with ×; states stay');
