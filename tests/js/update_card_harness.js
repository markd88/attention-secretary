// Run the window's actual update card (关于) against the Mac app's update events, without a browser.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  let checkingUpdate = false;'),source.indexOf('  // The desktop pet lives in the Mac app'));
function node(tag,text,cls){return {tag,textContent:text||"",className:cls,children:[],dataset:{},style:{},classList:{add(){},toggle(){}},
  append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},addEventListener(n,f){this[n]=f}};}
const text=el=>[el.textContent,...(el.children||[]).map(text)].filter(Boolean).join(' | ');
const line=node('div'),version=node('span'),about=node('a');about.dataset={};
const notes=node('details'),summary=node('summary'),list=node('ul');notes.querySelector=sel=>sel==='summary'?summary:list;
const sent=[];
const window={webkit:{messageHandlers:Object.fromEntries(['updateApp','cancelUpdate','installUpdate'].map(n=>[n,{postMessage:v=>sent.push([n,v])}]))}};
const document={querySelector:()=>about,createElement:tag=>node(tag)};
const button=(label,action)=>{const b=node('button',label);b.click=action;return b;};
const status={service:{version:'0.1.5',update:{current:'0.1.5',latest:'0.1.6',url:'https://x',published:true,downloaded:false,
  notes:{zh:['旧的'],en:['old']},latest_notes:{zh:['秘书记得更多'],en:['The secretary remembers more']}}}};
const build=new Function('$','node','t','button','inlineMarkdown','copyableInline','document','window','status','lang',
  snippet+';return {renderVersion};');
const check=node('button');
function renderer(lang){
  const table=(window.ATTENTION_STRINGS || {})[lang] || {};
  const translate=(s,v={})=>(table[s] || s).replace(/\{(\w+)\}/g,(m,k)=>v[k] ?? m);
  return build(id=>({'update-line':line,'app-version':version,'check-update':check,'release-notes':notes})[id],node,translate,
    button,x=>node('code',x),()=>{},document,window,status,lang);
}
const api=renderer('zh');
const find=label=>{const walk=el=>el.textContent===label?el:(el.children||[]).map(walk).find(Boolean);return walk(line);};
api.renderVersion(status.service);
assert.equal(find("看看改了什么"),undefined);
assert.match(text(line),/有新版本 0\.1\.6/);
// What the newer version changed, folded under the card.
assert.equal(summary.textContent,'0.1.6 改了什么'); assert.equal(notes.hidden,false); assert.equal(notes.open,false);
assert.deepEqual(list.children.map(li=>li.textContent),['秘书记得更多']);
// Words on the left, the one action on the right; no decorative icon.
const card=line.children[0];
assert.equal(card.className,'update-card');
assert.deepEqual(card.children.map(c=>c.className),['update-text','update-actions']);
assert.equal(card.children[1].children[0].textContent,'更新');
find('更新').click();
assert.deepEqual(sent.at(-1),['updateApp','0.1.6']);
window.ddUpdateEvent({event:'progress',received:18*1048576,total:29*1048576});
assert.match(text(line),/正在下载 0\.1\.6.*62% · 18 \/ 29 MB/); assert.equal(about.dataset.badge,'62%');
find('取消').click(); assert.deepEqual(sent.at(-1),['cancelUpdate','']);
window.ddUpdateEvent({event:'cancelled'});
assert.match(text(line),/有新版本/); assert.equal(about.dataset.badge,'');
window.ddUpdateEvent({event:'progress',received:5,total:10});
window.ddUpdateEvent({event:'failed',message:'HTTP 503'});
assert.match(text(line),/下载没有完成 \| HTTP 503/);
window.ddUpdateEvent({event:'ready',version:'0.1.6'});
// Downloaded: one line, no button; the install starts by itself (the app waits for the secretary to be idle).
assert.match(text(line),/更新已下载 · 0\.1\.6 \| 秘书空闲时会自动更新。/); assert.equal(find('重启并更新'),undefined);
assert.equal(about.dataset.badge,'');
assert.deepEqual(sent.filter(([name])=>name==='installUpdate'),[['installUpdate','0.1.6']]);
window.ddUpdateEvent({event:'waiting'}); api.renderVersion(status.service);
assert.equal(sent.filter(([name])=>name==='installUpdate').length,1,'asked once');
status.service.update={current:"0.1.6",published:true,checked_at:"2026-11-03T20:00:00Z"};
api.renderVersion(status.service);
assert.equal(text(line),'已是最新版本 | 11月3日检查');
assert.equal(line.children[0].children[1].children.length,0,'idle: 检查更新 is the action, no second button');
status.service.update.checked_at=new Date().toISOString();
api.renderVersion(status.service);
assert.match(text(line),/^已是最新版本 \| 今天 \d\d:\d\d 检查$/);
status.service.update.checked_at="2026-11-03T20:00:00Z";
assert.equal(check.hidden,false);
const stringsPath=require('path').join(require('path').dirname(process.argv[2]),'strings.js');
new Function('window',fs.readFileSync(stringsPath,'utf8'))(window);
const english=renderer('en');
english.renderVersion(status.service);
assert.equal(text(line),'Up to date | Checked Nov 3');
Object.assign(status.service.update,{latest:'0.1.8',downloaded:true});
english.renderVersion(status.service);
assert.match(text(line),/Update downloaded · 0\.1\.8.*idle/);
assert.equal(check.hidden,true);
console.log('update card: download progress, cancel, failure, downloaded, installs by itself');
