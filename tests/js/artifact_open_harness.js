// The window's 查看 on a saved result: a file that's gone or changed gets a plain message, other errors pass through.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  async function artifact(ident) {');
const snippet=source.slice(start,source.indexOf('  function renderDecisions(',start));
const fail=status=>async()=>{const e=new Error('server words');e.status=status;throw e;};
const make=api=>new Function('api','t','$','renderMarkdown',snippet+';return artifact;')(api,x=>x,()=>({replaceChildren(){},open:true,showModal(){}}),x=>x);
(async()=>{
  for(const status of [404,409]) await assert.rejects(make(fail(status))('a'),{message:'这份结果打不开了：文件可能被移动、删除或改动过。'});
  await assert.rejects(make(fail(401))('a'),{message:'server words'});
  await make(async()=>({text:async()=>'# ok'}))('a');
  console.log('artifact: a missing or changed file gets a plain message');
})().catch(error=>{console.error(error);process.exit(1);});
