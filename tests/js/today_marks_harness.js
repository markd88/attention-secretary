// Today's ✓ follows the item: done anywhere shows as done; restored, the ✓ goes; today's own marks stay.
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync(process.argv[2],'utf8');
const start=source.indexOf('  function effectiveMarks(');
const snippet=source.slice(start,source.indexOf('  function summaryEntries(',start));
const effectiveMarks=new Function(snippet+';return effectiveMarks;')();
const items={a:{id:'a',stage:'completed'},b:{id:'b',stage:'planned'},c:{id:'c',stage:'planned'},d:{id:'d',stage:'in_progress'}};
const marks={b:{state:'done',text:'b'},c:{state:'progress',note:'半'},d:{state:'skip'}};
const result=effectiveMarks(marks,id=>items[id],['a','b','c','d']);
assert.equal(result.a.state,'done','done in its details: shows done here too');
assert.equal(result.b,undefined,'restored: the ✓ goes');
assert.deepEqual(result.c,marks.c); assert.deepEqual(result.d,marks.d);
assert.equal(effectiveMarks({x:{state:'done',text:'gone'}},()=>undefined,['x']).x.state,'done','an item not loaded keeps its mark');
console.log("today's marks follow the item");
