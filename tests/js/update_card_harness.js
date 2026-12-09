// Run the window's actual update card (关于) against the Mac app's update events, without a browser.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  let updateNote = "";'),source.indexOf('  // The desktop pet lives in the Mac app'));
function node(tag,text,cls){return {tag,textContent:text||"",className:cls,children:[],dataset:{},style:{},classList:{add(){},toggle(){}},
  append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},addEventListener(n,f){this[n]=f}};}
const text=el=>[el.textContent,...(el.children||[]).map(text)].filter(Boolean).join(' | ');
const line=node('div'),version=node('span'),about=node('a');about.dataset={};
const sent=[];
const window={webkit:{messageHandlers:Object.fromEntries(['updateApp','cancelUpdate','installUpdate'].map(n=>[n,{postMessage:v=>sent.push([n,v])}]))}};
const document={querySelector:()=>about,createElement:tag=>node(tag)};
const button=(label,action)=>{const b=node('button',label);b.click=action;return b;};
const status={service:{version:'0.1.5',update:{current:'0.1.5',latest:'0.1.6',url:'https://x',published:true,downloaded:false}}};
const api=new Function('$','node','t','button','inlineMarkdown','copyableInline','document','window','status','lang',
  snippet+';return {renderVersion};')(id=>id==='update-line'?line:version,node,(x,v)=>v?x.replace(/\{(\w+)\}/g,(m,k)=>v[k]):x,
  button,x=>node('code',x),()=>{},document,window,status,'zh');
const find=label=>{const walk=el=>el.textContent===label?el:(el.children||[]).map(walk).find(Boolean);return walk(line);};
api.renderVersion(status.service);
assert.match(text(line),/有新版本 0\.1\.6/);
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
assert.match(text(line),/0\.1\.6 下载好了 \| 秘书空闲时会自动更新。/); assert.equal(find('重启并更新'),undefined);
assert.equal(about.dataset.badge,'');
assert.deepEqual(sent.filter(([name])=>name==='installUpdate'),[['installUpdate','0.1.6']]);
window.ddUpdateEvent({event:'waiting'}); api.renderVersion(status.service);
assert.equal(sent.filter(([name])=>name==='installUpdate').length,1,'asked once');
console.log('update card: download progress, cancel, failure, downloaded, installs by itself');
