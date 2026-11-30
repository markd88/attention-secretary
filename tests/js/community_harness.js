const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  let communityConfig ='),source.indexOf('  async function saveDownload('));
const elements={};
function $(id){return elements[id] ||= {attrs:{},textContent:'',addEventListener(event,fn){this[event]=fn;},removeAttribute(key){delete this.attrs[key];if(key==='href')delete this.href;},setAttribute(key,value){this.attrs[key]=value;}};}
let capability=null, calls=[],config={invite_url:'https://discord.gg/FJrfsAcnTR'},copied,announced;
const t=(text,values)=>values ? text.replace(/\{(\w+)\}/g,(_,key)=>values[key]) : text;
const controller=new Function('$','t','json','navigator','announce','URL','getCapability',
  'let capability=null,status={service:{version:"0.1.0",secret:"DO-NOT-COPY",project:"/private/project"}};'+snippet+
  ';return {loadCommunity,renderCommunity,communityURL,setCapability(value){capability=value;},clear(){communityConfig=null;}};')
  ($,t,async route=>{calls.push(route);if(config instanceof Error)throw config;return config;},{clipboard:{writeText:async text=>{copied=text;}}},text=>{announced=text;},URL);
(async()=>{
  controller.renderCommunity();
  assert.equal($('community-link').attrs['aria-disabled'],'true');
  await controller.loadCommunity();assert.equal(calls.length,0);
  controller.setCapability('local-capability');await controller.loadCommunity();
  assert.equal($('community-link').href,'https://discord.gg/FJrfsAcnTR');assert.deepEqual(calls,['/v1/community']);
  for(const bad of ['http://discord.gg/abc','https://discord.gg:443/abc','https://user@discord.gg/abc','https://discord.gg/abc?token=x','https://discord.gg/abc#id','https://discord.gg/abc/more','https://evil.example/abc',null]){
    assert.equal(controller.communityURL(bad),null,bad);
  }
  controller.clear();config={invite_url:null};await controller.loadCommunity();assert(!$('community-link').href);
  controller.clear();config=new Error('offline');await controller.loadCommunity();assert.equal($('community-link').attrs['aria-disabled'],'true');
  config={invite_url:'https://discord.gg/FJrfsAcnTR'};await controller.loadCommunity();assert($('community-link').href);
  console.log('community: capability timing, failure retry, inert invalid links');
})().catch(error=>{console.error(error);process.exitCode=1;});
