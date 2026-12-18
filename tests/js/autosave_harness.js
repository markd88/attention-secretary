const fs=require('fs'),assert=require('assert');
const js=fs.readFileSync(process.argv[2],'utf8');
const snippet=js.slice(js.indexOf('  function autosave('),js.indexOf('  autosave($("secretary-name")'));
class Field {constructor(){this.value='';this.dataset={};this.handlers={};this.form=new FieldForm();}addEventListener(k,f){(this.handlers[k]??=[]).push(f);}emit(k,e={preventDefault(){}}){for(const f of this.handlers[k]||[])f(e);}}
class FieldForm {constructor(){this.handlers={};}addEventListener(k,f){this.handlers[k]=f;}}
const listeners={};const window={addEventListener(k,f){listeners[k]=f;}};
const statuses={};const $=id=>statuses[id]??=( {textContent:'',fade:null} );
const autosave=new Function('$','t','window',snippet+';return autosave;')($,s=>s,window);
(async()=>{
 const f=new Field(),calls=[],resolves=[];
 const control=autosave(f,'status',50,value=>new Promise(resolve=>{calls.push(value);resolves.push(resolve);}));
 f.value='first';f.emit('input');f.emit('blur');f.form.handlers.submit({preventDefault(){}});
 await new Promise(r=>setTimeout(r,0)); assert.deepStrictEqual(calls,['first']);
 f.value='second';f.emit('input');f.emit('blur');f.value='third';f.emit('input');f.emit('blur');
 resolves[0]('saved');await new Promise(r=>setTimeout(r,0));assert.deepStrictEqual(calls,['first','third']);
 resolves[1]('saved');await new Promise(r=>setTimeout(r,0));assert.equal(f.dataset.edited,undefined);
 const composing=new Field(),values=[];
 autosave(composing,'ime',10,async v=>{values.push(v);});
 composing.emit('compositionstart');composing.value='半';composing.emit('input',{isComposing:true});composing.emit('blur');
 await new Promise(r=>setTimeout(r,25));assert.deepStrictEqual(values,[]);
 composing.value='完整';composing.emit('compositionend');await new Promise(r=>setTimeout(r,25));assert.deepStrictEqual(values,['完整']);
 const retry=new Field();let attempts=0;
 autosave(retry,'retry',10,async()=>{if(++attempts===1)throw Error('offline');return 'saved';});
 retry.value='retained';retry.emit('input');retry.emit('blur');await new Promise(r=>setTimeout(r,0));
 assert.equal(retry.dataset.edited,'1');listeners.online();await new Promise(r=>setTimeout(r,0));assert.equal(retry.dataset.edited,undefined);
 console.log('autosave: deduplicated, coalesced, IME-safe, retained and retried');
})().catch(e=>{console.error(e);process.exitCode=1;});
