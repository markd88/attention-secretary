// The window's badge when the Host can't be reached: unchanged for a while, then "reconnecting", never a stale state.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const snippet=source.slice(source.indexOf('  const RECONNECT_AFTER'),source.indexOf('  // ---- end of losing the Host'));
const badge={textContent:'秘书工作中',dataset:{state:'working'},disabled:true};
const api=new Function('$','t',snippet+';return {connectionLost,connectionBack,hostUnreachable};')(()=>badge,s=>s);
assert.equal(api.connectionLost(0),false); assert.equal(badge.textContent,'秘书工作中');     // one failure: unchanged
assert.equal(api.connectionLost(29000),false); assert.equal(badge.dataset.state,'working');
assert.equal(api.connectionLost(30000),true);
assert.equal(badge.textContent,'正在重新连接'); assert.equal(badge.dataset.state,'reconnecting'); assert.equal(badge.disabled,true);
api.connectionBack();                                                                         // back: counting starts over
assert.equal(api.connectionLost(100000),false);
assert.equal(api.hostUnreachable(new TypeError('Load failed')),true);                       // refused
assert.equal(api.hostUnreachable(Object.assign(new Error('x'),{name:'TimeoutError'})),true);  // no answer in 8 s
assert.equal(api.hostUnreachable({status:503}),true);
assert.equal(api.hostUnreachable({status:404}),false);                                     // the page's own request
assert.equal(api.hostUnreachable({status:409}),false);
console.log('ok');
